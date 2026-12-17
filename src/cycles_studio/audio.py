"""Bounded, optional audio analysis, capture and virtual monitoring."""

import array
import math
import subprocess
import sys
import time
from collections import deque
from dataclasses import dataclass, replace
from threading import Condition, Thread

from .audio_files import Export, WavCapture
from .audio_pacing import FifoMonitor
from .audio_playback import SpeakerMonitor

PCM_CHUNK = 4096
QUEUE_BLOCKS = 24
FFT_SIZE = 1024


def fft_magnitudes(samples):
    """Hann-windowed, radix-2 transform for a fixed-size mono sample window."""
    n = len(samples)
    values = [
        complex(v * (0.5 - 0.5 * math.cos(math.tau * i / (n - 1)))) for i, v in enumerate(samples)
    ]
    j = 0
    for i in range(1, n):
        bit = n // 2
        while j & bit:
            j ^= bit
            bit //= 2
        j ^= bit
        if j > i:
            values[i], values[j] = values[j], values[i]
    width = 2
    while width <= n:
        angle = -math.tau / width
        unit = complex(math.cos(angle), math.sin(angle))
        half = width // 2
        for start in range(0, n, width):
            phase = 1
            for offset in range(half):
                i = start + offset
                other = phase * values[i + half]
                values[i + half] = values[i] - other
                values[i] += other
                phase *= unit
        width *= 2
    return tuple(abs(value) * 4 / n for value in values[: n // 2])


@dataclass(frozen=True)
class AudioView:
    enabled: bool = False
    frames: int = 0
    peaks: tuple = (0.0, 0.0)
    rms: tuple = (0.0, 0.0)
    clipped: int = 0
    worker_dropped: int = 0
    host_dropped: int = 0
    waveform: tuple = ()
    spectrum: tuple = ()
    recording: bool = False
    capture_frames: int = 0
    capture_name: str | None = None
    saved_frames: int = 0
    partial_name: str | None = None
    exporting: bool = False
    export_name: str | None = None
    monitoring: bool = False
    monitor_path: str | None = None
    monitor_waiting: bool = False
    monitor_underruns: int = 0
    monitor_dropped: int = 0
    speaker_state: str = "off"
    speaker_frames: int = 0
    speaker_underruns: int = 0
    speaker_xruns: int = 0
    speaker_dropped: int = 0
    speaker_error: str | None = None
    notice: str | None = None


class Analyzer:
    def __init__(self):
        self.frames = self.clipped = 0
        self.history = deque(maxlen=FFT_SIZE)
        self.peaks = self.rms = (0.0, 0.0)

    def feed(self, data):
        samples = array.array("h")
        samples.frombytes(data)
        if sys.byteorder != "little":
            samples.byteswap()
        if not samples:
            return
        self.frames += len(samples) // 2
        self.clipped += sum(sample in (-32768, 32767) for sample in samples)
        stereo = samples[::2], samples[1::2]
        self.peaks = tuple(max(map(abs, channel)) / 32768 for channel in stereo)
        self.rms = tuple(
            math.sqrt(sum(sample * sample for sample in channel) / len(channel)) / 32768
            for channel in stereo
        )
        self.history.extend((left + right) / 65536 for left, right in zip(*stereo, strict=True))

    def fields(self):
        wave = list(self.history)
        mono = [0.0] * (FFT_SIZE - len(wave)) + wave
        return dict(
            frames=self.frames,
            peaks=self.peaks,
            rms=self.rms,
            clipped=self.clipped,
            waveform=tuple(mono[::8]),
            spectrum=fft_magnitudes(mono),
        )


class AudioEngine:
    """PCM copied by the session owner, with all processing on a second thread."""

    def __init__(
        self,
        monitor_factory=FifoMonitor,
        capture_factory=WavCapture,
        *,
        speaker_factory=SpeakerMonitor,
    ):
        self._lock = Condition()
        self._queue = deque()
        self._depth = self._controls = 0
        self._epoch = 0
        self._active = self._closing = False
        self._host_dropped = 0
        self._view = AudioView()
        self._capture_factory = capture_factory
        self._monitor_factory = monitor_factory
        self._speaker_factory = speaker_factory
        self._speaker = self._speaker_request = None
        self._capture = self._source = self._export = self._monitor = None
        self._capture_first = self._capture_dropped = None
        self._source_title = ""
        self._analysis = Analyzer()
        self._thread = Thread(target=self._run, name="Cycles Audio Lab")
        self._thread.start()

    @property
    def closed(self):
        return not self._thread.is_alive()

    @property
    def view(self):
        with self._lock:
            return self._view

    @property
    def stream(self):
        with self._lock:
            return self._epoch if self._active else None

    def enable(self):
        with self._lock:
            if not self._active and not self._closing and self._controls < 12:
                self._active = True
                self._epoch += 1
                self._enqueue("enable", self._host_dropped)

    def disable(self):
        with self._lock:
            if self._active:
                self._active = False
                self._stop_speaker()
                self._enqueue("disable", self._host_dropped)

    def close(self):
        with self._lock:
            self._active = False
            self._closing = True
            self._stop_speaker()
            self._lock.notify()

    def request(self, command, *args):
        with self._lock:
            if command == "speaker":
                return self._request_speaker(*args)
            if self._closing or self._controls >= 12:
                return False
            if not self._active and command not in {"export", "cancel_export"}:
                return False
            if command in {"record", "end_record"}:
                args = (self._host_dropped, *args)
            self._enqueue(command, *args)
            return True

    # Speaker requests bypass the queue. The published state changes with the
    # request, so a caller never acts on a state that a request has replaced.
    # Only the audio thread leaves "starting" or "stopping".

    def _request_speaker(self, endpoint):
        """Start one session, or stop with None. Stopping is idempotent."""
        if endpoint is None:
            self._stop_speaker()
            return True
        if not self._active or self._view.speaker_state != "off":
            return False
        self._speaker_request = endpoint
        self._publish(
            speaker_state="starting",
            speaker_frames=0,
            speaker_underruns=0,
            speaker_xruns=0,
            speaker_dropped=0,
            speaker_error=None,
        )
        self._lock.notify()
        return True

    def _stop_speaker(self):
        with self._lock:
            self._speaker_request = None
            if self._view.speaker_state != "off":
                self._publish(speaker_state="stopping")
                self._lock.notify()

    def _speaker_pending(self):
        return self._speaker_request is not None or self._view.speaker_state == "stopping"

    def _enqueue(self, command, *args):
        self._controls += 1
        self._queue.append((command, args))
        self._lock.notify()

    def feed(self, epoch, block):
        with self._lock:
            if not self._active or epoch != self._epoch:
                return
            if self._depth >= QUEUE_BLOCKS:
                self._host_dropped += block.frames
                return
            self._depth += 1
            self._queue.append(("pcm", (block, self._host_dropped)))
            self._lock.notify()

    def _publish(self, **fields):
        with self._lock:
            self._view = replace(self._view, **fields)

    def _run(self):
        last = 0.0
        actions = {
            "enable": self._enable,
            "disable": self._disable,
            "pcm": self._pcm,
            "record": self._record,
            "end_record": self._end_record,
            "export": self._begin_export,
            "cancel_export": self._cancel_export,
            "monitor": self._set_monitor,
        }
        try:
            while True:
                with self._lock:
                    now = time.monotonic()
                    outputs = (output for output in (self._monitor, self._speaker) if output)
                    interval = min(
                        (output.wait_time(now) for output in outputs),
                        default=0.05 if self._export is not None else 0.1 if self._active else None,
                    )
                    self._lock.wait_for(
                        lambda: self._queue or self._closing or self._speaker_pending(),
                        timeout=interval,
                    )
                    if not self._queue and self._closing:
                        break
                    entry = self._queue.popleft() if self._queue else None
                    if entry:
                        if entry[0] == "pcm":
                            self._depth -= 1
                        else:
                            self._controls -= 1
                self._apply_speaker_request()
                if entry:
                    name, args = entry
                    try:
                        actions[name](*args)
                    except (ValueError, OSError, TimeoutError, subprocess.SubprocessError) as exc:
                        self._publish(notice=self._reason(exc))
                now = time.monotonic()
                self._tick(now)
                if self.view.enabled and now - last >= 0.1:
                    self._publish(**self._analysis.fields())
                    last = now
        finally:
            for action in (self._close_speaker, self._disable, self._cancel_export):
                try:
                    action()
                except (ValueError, OSError, subprocess.SubprocessError):
                    self._publish(notice="audio_cleanup_failed")

    @staticmethod
    def _reason(exc):
        if isinstance(exc, FileExistsError):
            return "output_exists"
        return str(exc) if isinstance(exc, ValueError) else "audio_io"

    def _enable(self, host_origin):
        self._analysis = Analyzer()
        self._worker_origin = self._last_frame = None
        self._host_origin = host_origin
        self._publish(
            enabled=True,
            frames=0,
            peaks=(0.0, 0.0),
            rms=(0.0, 0.0),
            clipped=0,
            worker_dropped=0,
            host_dropped=0,
            waveform=(),
            spectrum=(),
            notice=None,
        )

    def _disable(self, dropped=None):
        try:
            self._end_record(dropped)
        finally:
            try:
                self._set_monitor(False)
            finally:
                if self.view.enabled:
                    if dropped is None:
                        with self._lock:
                            dropped = self._host_dropped
                    self._publish(
                        enabled=False,
                        host_dropped=dropped - self._host_origin,
                        **self._analysis.fields(),
                    )

    def _pcm(self, block, dropped):
        if self._worker_origin is None:
            self._worker_origin = block.dropped
        host = max(0, dropped - self._host_origin)
        worker = block.dropped - self._worker_origin
        self._publish(worker_dropped=worker, host_dropped=host)
        gap = self._last_frame is not None and block.start_frame != self._last_frame
        self._last_frame = block.start_frame + block.frames
        if not block.frames:
            return
        self._analysis.feed(block.data)
        if self._monitor is not None:
            self._monitor.feed(block.data)
        if self._speaker is not None:
            self._speaker.feed(block.data)
        if self._capture is not None:
            try:
                if dropped != self._capture_dropped or (gap and self._capture_first is not None):
                    raise ValueError("capture_gap")
                self._capture_first = block.start_frame
                self._capture.write(block.data)
                self._publish(capture_frames=self._capture.frames)
            except ValueError:
                self._end_record(dropped, incomplete=True)
                raise
            except OSError:
                self._end_record(dropped, keep=False)
                raise

    def _record(self, dropped, destination, title):
        if self._capture is None:
            self._capture = self._capture_factory(destination, title)
            self._capture_first = None
            self._capture_dropped = dropped
            self._publish(recording=True, capture_frames=0, notice=None)

    def _end_record(self, dropped=None, *, keep=True, incomplete=False):
        if self._capture is None:
            return
        capture, self._capture = self._capture, None
        try:
            if dropped is None:
                with self._lock:
                    dropped = self._host_dropped
            pending_drop = dropped != self._capture_dropped
            completed = capture.finish(keep)
            if completed and (incomplete or pending_drop):
                self._publish(partial_name=capture.output.path.name, notice="capture_incomplete")
            elif completed:
                self._source = capture.output
                self._source_title = capture.title
                self._publish(
                    capture_name=capture.output.path.name,
                    saved_frames=capture.frames,
                    notice="capture_saved",
                )
            else:
                self._publish(notice="capture_gap" if pending_drop else "capture_discarded")
        finally:
            self._publish(recording=False)

    def _begin_export(self, destination, codec, bitrate, title):
        if self._source is None or self._export is not None:
            return
        self._export = Export(
            self._source, destination, codec, bitrate, title or self._source_title
        )
        self._publish(exporting=True, export_name=None, notice=None)

    def _cancel_export(self):
        if self._export is not None:
            job, self._export = self._export, None
            try:
                job.cancel()
            finally:
                self._publish(exporting=False, notice="export_cancelled")

    def _set_monitor(self, enabled):
        if enabled and self._monitor is None:
            self._monitor = self._monitor_factory()
            self._publish(
                monitoring=True,
                monitor_path=str(self._monitor.path),
                monitor_waiting=True,
                monitor_underruns=0,
                monitor_dropped=0,
                notice=None,
            )
        elif not enabled and self._monitor is not None:
            monitor, self._monitor = self._monitor, None
            try:
                monitor.close()
            finally:
                self._publish(
                    monitoring=False,
                    monitor_path=None,
                    monitor_waiting=False,
                    monitor_underruns=monitor.underruns,
                    monitor_dropped=monitor.dropped,
                )

    def _apply_speaker_request(self):
        with self._lock:
            endpoint, self._speaker_request = self._speaker_request, None
            stopping = self._view.speaker_state == "stopping"
        if stopping:
            self._close_speaker()
        elif endpoint is not None:
            try:
                self._speaker = self._speaker_factory(endpoint)
            except (ValueError, OSError, subprocess.SubprocessError) as exc:
                self._publish(speaker_state="off", speaker_error=self._reason(exc))

    def _close_speaker(self, error=None):
        """Publish the state, reason and final counters of a session together."""
        speaker, self._speaker = self._speaker, None
        final = {}
        if speaker is not None:
            try:
                speaker.close()
            except (OSError, subprocess.SubprocessError):
                error = error or "audio_cleanup_failed"
                final["notice"] = "audio_cleanup_failed"
            final |= self._speaker_counters(speaker)
        if error is not None:
            final["speaker_error"] = error
        self._publish(speaker_state="off", **final)

    def _tick_speaker(self, now):
        speaker = self._speaker
        if speaker is None or self.view.speaker_state == "stopping":
            return
        try:
            speaker.pump(now)
        except (ValueError, OSError, subprocess.SubprocessError) as exc:
            self._close_speaker(self._reason(exc))
            return
        state = "starting" if speaker.waiting else "playing" if speaker.frames else "buffering"
        with self._lock:
            if self._view.speaker_state == "stopping":
                state = "stopping"
            self._publish(speaker_state=state, **self._speaker_counters(speaker))

    @staticmethod
    def _speaker_counters(speaker):
        return dict(
            speaker_frames=speaker.frames,
            speaker_underruns=speaker.underruns,
            speaker_xruns=speaker.xruns,
            speaker_dropped=speaker.dropped,
        )

    def _tick(self, now):
        self._tick_speaker(now)
        if self._monitor is not None:
            try:
                self._monitor.pump(now)
                self._publish(
                    monitor_waiting=self._monitor.waiting,
                    monitor_underruns=self._monitor.underruns,
                    monitor_dropped=self._monitor.dropped,
                )
            except OSError:
                notice = "monitor_failed"
                try:
                    self._set_monitor(False)
                except OSError:
                    notice = "audio_cleanup_failed"
                self._publish(notice=notice)
        if self._export is not None:
            try:
                outcome = self._export.poll()
            except (ValueError, OSError, subprocess.SubprocessError):
                outcome = "failed"
            if outcome:
                name = self._export.output.path.name if outcome == "complete" else None
                self._export = None
                self._publish(exporting=False, export_name=name, notice=f"export_{outcome}")
