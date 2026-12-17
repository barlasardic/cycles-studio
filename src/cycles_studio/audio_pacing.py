"""Bounded wall-clock pacing for local PCM pipes."""

import errno
import os
import tempfile
import time
from pathlib import Path

from .audio_files import FRAME_BYTES
from .protocol import PCM_RATE

MONITOR_FRAMES = 960
MONITOR_LIMIT = 10 * MONITOR_FRAMES
MONITOR_START = 5 * MONITOR_FRAMES
MONITOR_INTERVAL = MONITOR_FRAMES / PCM_RATE
MONITOR_CATCHUP = 2


class PacedOutput:
    """Write whole stereo packets to an explicitly connected nonblocking pipe.

    Every guest frame accepted by feed() is in exactly one place: the buffer,
    `frames` once the pipe has taken it, or `dropped` once it is discarded.
    Inserted silence appears only in `underruns`.
    """

    def __init__(self):
        self.fd = None
        self.buffer = bytearray()
        self.frames = self.underruns = self.dropped = 0
        self.next_tick = None
        self.retry_at = 0.0

    @property
    def waiting(self):
        return self.fd is None

    def feed(self, data):
        if self.waiting:
            return
        self.buffer.extend(data)
        excess = len(self.buffer) - MONITOR_LIMIT * FRAME_BYTES
        if excess > 0:
            del self.buffer[:excess]
            self.dropped += excess // FRAME_BYTES
        if self.next_tick is None and len(self.buffer) >= MONITOR_START * FRAME_BYTES:
            self.next_tick = time.monotonic()

    def wait_time(self, now):
        if self.next_tick is None:
            return 0.01
        return max(0.0, max(self.next_tick, self.retry_at) - now)

    def pump(self, now):
        if self.waiting:
            self._connect()
            return
        if self.next_tick is None or now < max(self.next_tick, self.retry_at):
            return
        due = 1 + int((now - self.next_tick) / MONITOR_INTERVAL)
        missed = max(0, due - MONITOR_CATCHUP)
        self.underruns += missed
        self.next_tick += missed * MONITOR_INTERVAL
        limit = MONITOR_FRAMES * FRAME_BYTES
        for _ in range(min(due, MONITOR_CATCHUP)):
            data = bytes(self.buffer[:limit])
            missing = limit - len(data)
            try:
                # 3,840 bytes is within Linux PIPE_BUF. A full pipe
                # refuses the packet atomically.
                written = os.write(self.fd, data + bytes(missing))
            except BlockingIOError:
                self.retry_at = now + 0.002
                return
            except BrokenPipeError:
                self._broken_pipe()
                return
            # Count each packet before the next write can fail.
            accepted = min(written, len(data)) // FRAME_BYTES
            del self.buffer[: accepted * FRAME_BYTES]
            self.frames += accepted
            if written != limit:
                raise OSError("partial PCM packet")
            self.underruns += int(missing > 0)
            self.next_tick += MONITOR_INTERVAL
            self.retry_at = 0.0

    def _discard(self):
        self.dropped += len(self.buffer) // FRAME_BYTES
        self.buffer.clear()

    def _disconnect(self):
        self._discard()
        self.next_tick = None
        self.retry_at = 0.0
        if self.fd is not None:
            fd, self.fd = self.fd, None
            os.close(fd)


class FifoMonitor(PacedOutput):
    """Paced non-blocking PCM writer to one private, explicitly read FIFO."""

    def __init__(self):
        super().__init__()
        self.temp = tempfile.TemporaryDirectory(prefix="cycles-monitor-", dir="/tmp")
        self.path = Path(self.temp.name) / "stereo-s16le-48000.fifo"
        try:
            os.mkfifo(self.path, 0o600)
            self.identity = self.path.lstat()
        except BaseException:
            self.temp.cleanup()
            raise

    def _connect(self):
        try:
            fd = os.open(self.path, os.O_WRONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
        except OSError as exc:
            if exc.errno == errno.ENXIO:
                return
            raise
        if not os.path.samestat(os.fstat(fd), self.identity):
            os.close(fd)
            raise OSError("virtual monitor endpoint changed")
        self.fd = fd

    def _broken_pipe(self):
        self._disconnect()

    def close(self):
        self._disconnect()
        self.temp.cleanup()
