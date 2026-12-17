"""Firmware-free profile and desktop session controller. No Qt or emulator imports."""

import tomllib
from collections import deque
from dataclasses import dataclass, replace
from pathlib import Path
from threading import Condition, Event, Thread
from time import monotonic

from . import errors, protocol
from .adapter import ROOT, EmulatorSession, LcdFrame, Progress, State, StopReport
from .audio import PCM_CHUNK, AudioEngine

PROFILE_PATH = ROOT / ".cycles/digiemu/devices/model-cycles.toml"
SLICE_MS = 20
DISPLAY_INTERVAL_MS = 40
INPUT_BATCH = 8


@dataclass(frozen=True)
class Profile:
    keys: tuple[str, ...]
    pads: tuple[str, ...]
    trigs: tuple[str, ...]
    encoders: tuple[tuple[int, str], ...]
    leds: dict[int, str]


def read_profile(path=PROFILE_PATH):
    with path.open("rb") as stream:
        panel = tomllib.load(stream)["panel"]
    groups = {group["name"]: group["codes"] for group in panel["group"]}
    labels = panel["labels"]
    keys, pads, trigs = (
        tuple(labels[str(code)] for code in groups[group]) for group in ("keys", "pads", "trigs")
    )
    return Profile(
        keys,
        pads,
        trigs,
        tuple((code, panel["encoder_labels"][str(code)]) for code in groups["encoders"]),
        {int(led): labels[str(code)] for led, code in panel["leds"].items()},
    )


@dataclass(frozen=True)
class PanelView:
    phase: str = "idle"
    progress: Progress | None = None
    lcd: LcdFrame | None = None
    leds: frozenset[int] = frozenset()
    busy: int = 0
    error: str | None = None
    report: StopReport | None = None


@dataclass(frozen=True)
class Input:
    op: str
    control: str | int
    value: int | None = None


class PanelController:
    """One owner thread, a bounded command queue and one replaceable view.

    Presses reserve space for their releases. Rejected presses never send a
    release to the guest. Stopping discards queued work before the next RPC.
    """

    def __init__(self, session_factory=EmulatorSession):
        self._factory = session_factory
        self.audio = AudioEngine()
        self._lock = Condition()
        self._view = PanelView()
        self._inputs = deque()
        self._held = set()
        self._request = None
        self._cancel = Event()
        self._closing = False
        self._thread = Thread(target=self._run, name="Cycles panel session")
        self._thread.start()

    @property
    def view(self):
        with self._lock:
            return self._view

    @property
    def closed(self):
        return not self._thread.is_alive() and self.audio.closed

    def start(self, source, *, expected_sha256=None, storage=None):
        path = Path(source)
        if path.suffix.lower() not in {".zip", ".syx"}:
            return False
        with self._lock:
            if self._closing or self._view.phase not in {"idle", "stopped", "failed"}:
                return False
            self._cancel = Event()
            self._request = path, expected_sha256, storage
            self._view = PanelView("starting")
            self._lock.notify()
            return True

    def stop(self):
        with self._lock:
            self._stop()

    def close(self):
        with self._lock:
            self._closing = True
            self._stop()
            self._lock.notify()

    def _stop(self):
        if self._view.phase in {"starting", "ready"}:
            self._view = PanelView("stopping")
            self._inputs.clear()
            self._held.clear()
            self._cancel.set()
            self.audio.disable()

    def press(self, control, velocity=None):
        with self._lock:
            if self._view.phase != "ready" or control in self._held:
                return False
            if not self._space(2):
                return False
            self._held.add(control)
            self._inputs.append(Input("press", control, velocity))
            return True

    def release(self, control):
        with self._lock:
            if control in self._held:
                self._held.remove(control)
                self._inputs.append(Input("release", control))

    def turn(self, encoder, detents):
        with self._lock:
            if self._view.phase == "ready" and self._space(1):
                self._inputs.append(Input("turn", encoder, detents))

    def _space(self, needed):
        if len(self._inputs) + len(self._held) + needed <= protocol.MAX_PENDING_INPUTS:
            return True
        self._busy()
        return False

    def _busy(self):
        self._view = replace(self._view, busy=self._view.busy + 1)

    def _progress(self, progress):
        with self._lock:
            if self._view.phase == "starting":
                self._view = replace(self._view, progress=progress)

    def _run(self):
        try:
            while True:
                with self._lock:
                    self._lock.wait_for(lambda: self._closing or self._request is not None)
                    if self._request is None:
                        return
                    request, self._request = self._request, None
                self._run_session(*request)
        finally:
            self.audio.close()

    def _run_session(self, path, expected_sha256, storage):
        session = report = failure = None
        try:
            if not self._cancel.is_set():
                session = self._factory(path)
                options = {}
                if expected_sha256 is not None:
                    options["expected_sha256"] = expected_sha256
                if storage is not None:
                    options["storage"] = storage
                ready = session.start(
                    progress=self._progress, cancel=self._cancel.is_set, **options
                )
                self._play(session, ready)
        except errors.Cancelled:
            if not self._cancel.is_set():
                failure = errors.Cancelled.code
        except errors.StudioError as exc:
            failure = exc.code
        except Exception:
            failure = "studio_error"
        finally:
            self.audio.disable()
            if session is not None:
                try:
                    report = session.stop()
                    if session.state is State.FAILED and session.error is not None:
                        failure = failure or session.error.code
                    if report.source_unchanged is False or report.copy_unchanged is False:
                        failure = failure or errors.IntegrityError.code
                    if not report.workspace_removed:
                        failure = failure or "cleanup_failed"
                except errors.StudioError as exc:
                    failure = failure or exc.code
                except Exception:
                    failure = failure or "cleanup_failed"
            with self._lock:
                self._inputs.clear()
                self._held.clear()
                self._view = PanelView(
                    "failed" if failure else "stopped", error=failure, report=report
                )

    def _play(self, session, ready):
        if self._cancel.is_set():
            return
        lcd, leds = session.lcd(), session.leds()
        with self._lock:
            if self._cancel.is_set():
                return
            self._view = PanelView("ready", lcd=lcd, leds=leds)

        held = set()
        epoch = None
        emulated_ms = ready.emulated_ms
        deadline = monotonic()
        next_display = ready.emulated_ms + DISPLAY_INTERVAL_MS
        while not self._cancel.is_set():
            # Allow a single slice of catch-up after a late wake. A slow
            # worker cannot accumulate a backlog of unpaced slices.
            deadline = max(deadline, monotonic() - SLICE_MS / 1000)
            for _ in range(INPUT_BATCH):
                with self._lock:
                    if self._cancel.is_set() or not self._inputs:
                        break
                    command = self._inputs.popleft()
                self._send(session, command, held)

            if self._cancel.is_set():
                break
            requested = self.audio.stream
            if requested != epoch:
                epoch = requested
                if epoch is not None:
                    self._discard_old_pcm(session, epoch)
            result = session.advance(SLICE_MS)
            if result.halted:
                raise errors.GuestHalted()
            if epoch is not None and epoch == self.audio.stream and result.pcm_frames:
                self.audio.feed(epoch, session.pcm(PCM_CHUNK))
            if not self._cancel.is_set() and result.emulated_ms >= next_display:
                if result.frames != lcd.sequence:
                    lcd = session.lcd()
                leds = session.leds()
                next_display = result.emulated_ms + DISPLAY_INTERVAL_MS
                with self._lock:
                    if not self._cancel.is_set() and (
                        lcd != self._view.lcd or leds != self._view.leds
                    ):
                        self._view = replace(self._view, lcd=lcd, leds=leds)
            deadline += (result.emulated_ms - emulated_ms) / 1000
            emulated_ms = result.emulated_ms
            self._cancel.wait(max(0.0, deadline - monotonic()))

    def _discard_old_pcm(self, session, epoch):
        # The worker retains at most two seconds. No advance runs during this flush.
        for _ in range(3):
            if self._cancel.is_set() or epoch != self.audio.stream:
                return
            block = session.pcm()
            if not block.frames:
                self.audio.feed(epoch, block)
                return

    def _send(self, session, command, held):
        try:
            if command.op == "press":
                session.press(command.control, velocity=command.value)
                held.add(command.control)
            elif command.op == "release":
                if command.control in held:
                    session.release(command.control)
                    held.remove(command.control)
            else:
                session.turn(command.control, command.value)
        except errors.LimitExceeded:
            if command.op == "release":
                # The worker guarantees release of accepted presses at capacity.
                raise
            with self._lock:
                if self._view.phase == "ready":
                    self._busy()
