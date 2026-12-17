"""Measure a confined stock Model:Cycles session using aggregate counters."""

import argparse
import json
import resource
import sys
from dataclasses import asdict, dataclass
from pathlib import Path
from time import perf_counter, sleep

from benchmarks.stock_realtime import ACTIONS

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from cycles_studio.adapter import Deadlines, EmulatorSession  # noqa: E402
from cycles_studio.errors import StudioError  # noqa: E402
from cycles_studio.protocol import EXECUTION_MODES, PCM_RATE  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
STEP_MS = 20
STEPS_PER_SECOND = 1000 // STEP_MS


class IncompleteRun(Exception):
    """A fixed, path-free failure reason."""


@dataclass
class AudioMetrics:
    next_frame: int
    dropped_at_boot: int
    dropped: int
    received: int = 0
    gaps: int = 0
    continuous: bool = True

    def collect(self, block):
        gap = block.start_frame - self.next_frame
        self.gaps += max(gap, 0)
        self.continuous &= gap == 0 and block.dropped == self.dropped
        self.received += block.frames
        self.next_frame = block.start_frame + block.frames
        self.dropped = block.dropped


def sample(session, ready, steps, *, actions, paced=False, observer=None):
    # Boot may already have generated PCM. Exclude it from the timed sample.
    initial = session.pcm()
    while initial.frames:
        initial = session.pcm()
    audio = AudioMetrics(initial.start_frame, initial.dropped, initial.dropped)

    start = perf_counter()
    requested_seconds = steps / STEPS_PER_SECOND
    host_limit = max(30, 10 * requested_seconds)
    latest = ready
    produced = misses = completed = 0
    failure = None
    for step in range(steps):
        now = perf_counter()
        if now - start >= host_limit:
            failure = "workload_wall_limit"
            break
        if paced:
            delay = start + step / STEPS_PER_SECOND - now
            if delay > 0:
                sleep(delay)
        for op, args, kwargs in actions.get(step, ()):
            getattr(session, op)(*args, **kwargs)
        latest = session.advance(STEP_MS)
        produced += latest.pcm_frames
        block = session.pcm()
        audio.collect(block)
        if latest.halted:
            failure = "guest_halted"
            break
        if observer is not None:
            observer(session, step, block)
        completed += 1
        misses += perf_counter() > start + completed / STEPS_PER_SECOND
    wall = perf_counter() - start
    state = session.status()
    guest_ms = latest.emulated_ms - ready.emulated_ms
    return {
        "workload_wall_seconds": wall,
        "advances_completed": completed,
        "guest_elapsed_ms": guest_ms,
        "guest_realtime_ratio": guest_ms / (1000 * wall),
        "lcd_updates": latest.frames - ready.frames,
        "pcm_sample_rate_hz": PCM_RATE,
        "pcm_frames_produced": produced,
        "pcm_frames_received": audio.received,
        "pcm_frames_per_wall_second": audio.received / wall,
        "pcm_frames_dropped_at_boot": audio.dropped_at_boot,
        "pcm_frames_dropped_in_workload": audio.dropped - audio.dropped_at_boot,
        "pcm_frame_gaps_in_workload": audio.gaps,
        "deadline_misses": misses,
        "inputs_drained": state["pending_inputs"] == 0,
        "pcm_continuous": audio.continuous and audio.received == produced,
    }, failure


def run_stock(firmware, execution, seconds, *, actions, paced=False, observer=None):
    """Run in a fresh CLI process that starts exactly one worker."""
    report = {
        "status": "skipped",
        "execution": execution,
        "requested_guest_seconds": seconds,
        "advance_ms": STEP_MS,
        "paced": paced,
    }
    if firmware is None or not firmware.exists():
        report["reason"] = "firmware_missing"
        return report
    if sys.platform != "linux":
        report["reason"] = "runtime_unavailable"
        return report

    before = resource.getrusage(resource.RUSAGE_CHILDREN)
    if before.ru_maxrss:
        raise IncompleteRun("worker_resource_scope_unavailable")
    session = EmulatorSession(firmware, execution=execution, deadlines=Deadlines(command=10))
    start = perf_counter()
    report["status"] = "fail"
    failure = None
    try:
        ready = session.start()
        report["boot_wall_seconds"] = perf_counter() - start
        metrics, failure = sample(
            session,
            ready,
            seconds * STEPS_PER_SECOND,
            actions=actions,
            paced=paced,
            observer=observer,
        )
        report.update(metrics)
    except StudioError as exc:
        failure = exc.code
    except IncompleteRun as exc:
        failure = str(exc)
    finally:
        stop = session.stop()
        wall = perf_counter() - start

    report["cleanup"] = asdict(stop)
    if stop.started:
        usage = resource.getrusage(resource.RUSAGE_CHILDREN)
        cpu = usage.ru_utime - before.ru_utime + usage.ru_stime - before.ru_stime
        report.update(
            worker_lifecycle_wall_seconds=wall,
            worker_cpu_seconds=cpu,
            worker_cpu_percent_one_core=100 * cpu / wall,
            worker_peak_rss_kib=usage.ru_maxrss,
        )
    if failure == "runtime_unavailable" and not stop.started:
        report["status"] = "skipped"
    elif failure is None:
        if not (
            stop.graceful
            and stop.workspace_removed
            and stop.source_unchanged
            and stop.copy_unchanged
            and stop.storage_committed is None
        ):
            failure = "cleanup_or_integrity"
        elif not (report["pcm_continuous"] and report["inputs_drained"]):
            failure = "workload_integrity"
        else:
            report["status"] = "pass"
    if failure is not None:
        report["reason"] = failure
    return report


def new_report_directory(path):
    """Require a new directory below an existing parent outside the checkout."""
    if not path.name or path.name == "..":
        raise IncompleteRun("invalid_report_directory")
    parent = path.parent.resolve(strict=True)
    destination = parent / path.name
    if destination.is_relative_to(ROOT):
        raise IncompleteRun("report_directory_inside_checkout")
    destination.mkdir(mode=0o700)
    return destination


def markdown(report):
    def rows(fields, prefix=""):
        for key, value in fields.items():
            label = prefix + key.replace("_", " ")
            if isinstance(value, dict):
                yield from rows(value, label + " / ")
            else:
                yield f"| {label} | `{json.dumps(value)}` |"

    lines = [
        f"# Cycles Studio stock run · {report['status'].upper()}",
        "",
        "| Measurement | Value |",
        "| --- | --- |",
        *rows(report),
    ]
    return "\n".join(lines) + "\n"


def write_reports(destination, report):
    payload = json.dumps(report, indent=2, allow_nan=False)
    for name, contents in (("report.json", payload + "\n"), ("report.md", markdown(report))):
        with (destination / name).open("x", encoding="utf-8") as output:
            output.write(contents)


def argument_parser(description):
    parser = argparse.ArgumentParser(description=description)
    parser.add_argument("--stock", type=Path, help="Local verified stock OS 1.13 ZIP or SYX")
    parser.add_argument("--execution", choices=EXECUTION_MODES, default="baseline")
    parser.add_argument("--output", required=True, type=Path, help="New directory outside checkout")
    return parser


def execute(args, run):
    try:
        destination = new_report_directory(args.output)
        report = run(args)
        write_reports(destination, report)
    except (OSError, IncompleteRun) as exc:
        reason = str(exc) if isinstance(exc, IncompleteRun) else "input_or_report_io"
        print(json.dumps({"status": "fail", "reason": reason}))
        return 1
    print(json.dumps(report, allow_nan=False))
    return {"pass": 0, "fail": 1, "skipped": 2}[report["status"]]


def main():
    args = argument_parser(__doc__).parse_args()
    return execute(args, lambda args: run_stock(args.stock, args.execution, 2, actions=ACTIONS))


if __name__ == "__main__":
    raise SystemExit(main())
