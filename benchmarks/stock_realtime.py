"""Compare real stock session execution modes without saving guest data."""

import argparse
import hashlib
import json
import math
import sys
from dataclasses import dataclass
from pathlib import Path
from time import perf_counter

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from cycles_studio.adapter import EmulatorSession  # noqa: E402
from cycles_studio.errors import StudioError  # noqa: E402
from cycles_studio.panel import read_profile  # noqa: E402
from cycles_studio.protocol import EXECUTION_MODES, PCM_RATE  # noqa: E402

ACTIONS = {
    0: (("press", ("T1",), {"velocity": 117}),),
    6: (("release", ("T1",), {}),),
    20: (("press", ("PLAY",), {}),),
    24: (("release", ("PLAY",), {}),),
    92: (("press", ("STOP",), {}),),
    96: (("release", ("STOP",), {}),),
}
PHASES = (("pad", 0, 20), ("play", 20, 92), ("stop", 92, 100))


class InvalidSample(Exception):
    pass


@dataclass(frozen=True)
class Observation:
    pcm: bytes
    pcm_frames: int
    lcd_pixels: bytes
    lcd_timing: tuple
    leds: frozenset
    emulated_ms: float
    queues: tuple


def observe(digest, *values):
    digest.update(json.dumps(values, separators=(",", ":")).encode())
    digest.update(b"\n")


def screen_exercise(session):
    before = session.lcd().data
    after = []
    for control in ("MACHINE", "BACK"):
        session.press(control)
        if session.advance(100).halted:
            raise InvalidSample("guest halted")
        session.release(control)
        if session.advance(300).halted:
            raise InvalidSample("guest halted")
        after.append(session.lcd().data)
    return before != after[0] and after[0] != after[1], hashlib.sha256(b"".join(after)).digest()


def audio_levels(data):
    words = memoryview(data).cast("h")
    channels = [words[::2], words[1::2]]
    return {
        "peak_s16": [max(map(abs, channel), default=0) for channel in channels],
        "rms_s16": [
            round(math.sqrt(sum(value * value for value in channel) / len(channel)), 3)
            if channel
            else 0
            for channel in channels
        ],
    }


def pcm_alignment(baseline, candidate):
    """Maximize normalized stereo dot product with up to 2048 sampled frames."""
    limit = 256
    shared = min(len(baseline), len(candidate)) // 4
    if shared <= 2 * limit:
        return None
    left = memoryview(baseline).cast("h")
    right = memoryview(candidate).cast("h")
    stride = math.ceil((shared - 2 * limit) / 2048)
    samples = [(2 * i, left[2 * i], left[2 * i + 1]) for i in range(limit, shared - limit, stride)]
    left_power = sum(a * a + b * b for _, a, b in samples)
    if not left_power:
        return None

    scores = []
    for lag in range(-limit, limit + 1):
        offset = 2 * lag
        dot = right_power = 0
        for i, a, b in samples:
            c, d = right[i + offset], right[i + offset + 1]
            dot += a * c + b * d
            right_power += c * c + d * d
        if right_power:
            scores.append((dot / math.sqrt(left_power * right_power), lag))
    if not scores:
        return None
    score, lag = max(scores, key=lambda item: (item[0], -abs(item[1])))
    return {"candidate_lag_frames": lag, "similarity": round(score, 6)}


def compare_observations(baseline, candidate):
    fields = Observation.__dataclass_fields__
    first_divergence = {}
    led_mismatches = queue_mismatches = 0
    max_drift = 0.0
    for step, (earlier, newer) in enumerate(zip(baseline, candidate, strict=True)):
        for field in fields:
            if getattr(earlier, field) != getattr(newer, field):
                # The ready state precedes the numbered 20 ms advances.
                first_divergence.setdefault(field, step - 1 if step else "ready")
        led_mismatches += int(earlier.leds != newer.leds)
        queue_mismatches += int(earlier.queues != newer.queues)
        max_drift = max(max_drift, abs(earlier.emulated_ms - newer.emulated_ms))
    return {
        "first_divergence": first_divergence,
        "led_mismatches": led_mismatches,
        "queue_mismatches": queue_mismatches,
        "max_abs_emulated_drift_ms": round(max_drift, 3),
    }


def measure(session, play_id, stop_id):
    start = perf_counter()
    ready = session.start()
    boot_seconds = perf_counter() - start
    first = session.lcd()
    existing = session.pcm()
    if existing.dropped or session.pcm().frames:
        raise InvalidSample("initial PCM drain")
    next_frame = existing.start_frame + existing.frames
    digests = {
        name: hashlib.sha256()
        for name in ("pcm", "pcm_boundaries", "lcd_pixels", "lcd_timing", "leds", "input_timing")
    }
    phases = {}
    play_seen = False
    transport_stopped = False
    audio = bytearray()
    first_leds = session.leds()
    observations = [
        Observation(
            b"",
            0,
            hashlib.sha256(first.data).digest(),
            (first.sequence, first.emulated_ms),
            first_leds,
            ready.emulated_ms,
            (session.status()["pending_inputs"],),
        )
    ]
    digests["lcd_pixels"].update(first.data)
    observe(digests["lcd_timing"], first.sequence, first.emulated_ms)
    observe(digests["leds"], sorted(first_leds))
    observe(digests["input_timing"], ready.emulated_ms)
    for phase, begin, end in PHASES:
        frames = 0
        times = dict(advance=0.0, pcm=0.0, observations=0.0, input=0.0)
        phase_start = perf_counter()
        for step in range(begin, end):
            queues = []
            start = perf_counter()
            for op, args, kwargs in ACTIONS.get(step, ()):
                result = getattr(session, op)(*args, **kwargs)
                queues.append(result["pending_inputs"])
                observe(digests["input_timing"], step, op, queues[-1])
            times["input"] += perf_counter() - start

            start = perf_counter()
            advance = session.advance(20)
            times["advance"] += perf_counter() - start
            if advance.halted:
                raise InvalidSample("guest halted")

            start = perf_counter()
            pcm = session.pcm(4096)
            times["pcm"] += perf_counter() - start
            if pcm.frames != advance.pcm_frames or pcm.start_frame != next_frame or pcm.dropped:
                raise InvalidSample("PCM discontinuity")
            digests["pcm"].update(pcm.data)
            observe(digests["pcm_boundaries"], pcm.frames)
            audio.extend(pcm.data)
            next_frame += pcm.frames
            frames += pcm.frames

            start = perf_counter()
            lcd, leds, status = session.lcd(), session.leds(), session.status()
            times["observations"] += perf_counter() - start
            digests["lcd_pixels"].update(lcd.data)
            observe(digests["lcd_timing"], lcd.sequence, lcd.emulated_ms)
            observe(digests["leds"], sorted(leds))
            observe(digests["input_timing"], advance.emulated_ms, status["pending_inputs"])
            queues.append(status["pending_inputs"])
            observations.append(
                Observation(
                    hashlib.sha256(pcm.data).digest(),
                    pcm.frames,
                    hashlib.sha256(lcd.data).digest(),
                    (lcd.sequence, lcd.emulated_ms),
                    leds,
                    advance.emulated_ms,
                    tuple(queues),
                )
            )
            if phase == "play":
                play_seen |= play_id in leds
            if phase == "stop":
                transport_stopped = stop_id in leds and play_id not in leds

        elapsed = perf_counter() - phase_start
        phases[phase] = {
            "seconds": elapsed,
            "frames": frames,
            "speed": (frames / PCM_RATE) / elapsed,
            "rpc_seconds": times,
        }
    total_seconds = sum(phase["seconds"] for phase in phases.values())
    total_frames = sum(phase["frames"] for phase in phases.values())
    levels = audio_levels(audio)
    lcd_changed, screen_digest = screen_exercise(session)
    summary = {
        "boot_seconds": boot_seconds,
        "seconds": total_seconds,
        "frames": total_frames,
        "speed": (total_frames / PCM_RATE) / total_seconds,
        "phases": phases,
        "levels": levels,
        "both_channels_nonzero": all(levels["peak_s16"]),
        "play_seen": play_seen,
        "transport_stopped": transport_stopped,
        "inputs_drained": status["pending_inputs"] == 0,
        "lcd_changed": lcd_changed,
        "dropped_frames": pcm.dropped,
    }
    fingerprints = {name: digest.digest() for name, digest in digests.items()}
    fingerprints["lcd_machine_and_back"] = screen_digest
    return summary, fingerprints, observations, audio


def run(source, execution, play_id, stop_id):
    with EmulatorSession(source, execution=execution) as session:
        summary, digests, observations, audio = measure(session, play_id, stop_id)
    report = session.stop()
    cleanup = (
        report.graceful
        and report.workspace_removed
        and report.source_unchanged
        and report.copy_unchanged
    )
    summary["clean_stop"] = bool(cleanup)
    return summary, digests, observations, audio


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("stock", type=Path, help="Local verified Model:Cycles OS 1.13 ZIP or SYX")
    parser.add_argument("--candidate", choices=EXECUTION_MODES[1:], default="bounded-idle")
    args = parser.parse_args()
    try:
        ids = {label: led for led, label in read_profile().leds.items()}
        play_id, stop_id = ids["PLAY"], ids["STOP"]
    except (OSError, ValueError, KeyError):
        print(json.dumps({"error": "profile unavailable"}))
        return 1

    success = True
    baseline = None
    for mode in ("baseline", args.candidate):
        try:
            summary, digests, observations, audio = run(args.stock, mode, play_id, stop_id)
        except StudioError as exc:
            print(json.dumps({"execution": mode, "error": exc.code}), flush=True)
            return 1
        except InvalidSample as exc:
            print(json.dumps({"execution": mode, "error": str(exc)}), flush=True)
            return 1
        summary["execution"] = mode
        if baseline is None:
            baseline = digests, observations, audio
        else:
            baseline_digests, baseline_observations, baseline_audio = baseline
            summary["matches_baseline"] = {
                name: value == baseline_digests[name] for name, value in digests.items()
            }
            if not all(summary["matches_baseline"].values()):
                summary["differences"] = compare_observations(baseline_observations, observations)
            if not summary["matches_baseline"]["pcm"]:
                summary["pcm_alignment"] = pcm_alignment(baseline_audio, audio)
            success &= all(summary["matches_baseline"].values())
        success &= all(
            summary[key]
            for key in (
                "clean_stop",
                "both_channels_nonzero",
                "play_seen",
                "transport_stopped",
                "inputs_drained",
                "lcd_changed",
            )
        )
        print(json.dumps(summary), flush=True)
    return 0 if success else 1


if __name__ == "__main__":
    raise SystemExit(main())
