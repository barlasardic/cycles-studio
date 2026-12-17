"""Exclusive local audio outputs and streaming encoding on the host."""

import os
import shutil
import stat
import struct
import subprocess
import time
import wave
from pathlib import Path

from .adapter import ROOT
from .protocol import PCM_RATE

CHANNELS = 2
FRAME_BYTES = 4
BITRATES = (128, 192, 256, 320)
MAX_WAV_FRAMES = (2**32 - 4096) // FRAME_BYTES
EXPORT_TIMEOUT = 180


def clean_title(title):
    return "".join(char for char in title if char.isprintable()).strip()[:120]


class ExclusiveOutput:
    """Own a newly created regular file in an already existing directory."""

    def __init__(self, destination, suffix):
        path = Path(destination)
        if not path.is_absolute() or path.suffix.lower() != suffix:
            raise ValueError("invalid_destination")
        parent = path.parent.resolve(strict=True)
        if parent.is_relative_to(ROOT):
            raise ValueError("checkout_destination")
        self.path = parent / path.name
        self.dir_fd = os.open(parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            if Path(f"/proc/self/fd/{self.dir_fd}").resolve(strict=True) != parent:
                raise ValueError("invalid_destination")
            flags = os.O_CREAT | os.O_EXCL | os.O_RDWR | os.O_NOFOLLOW
            fd = os.open(path.name, flags, 0o600, dir_fd=self.dir_fd)
        except BaseException:
            os.close(self.dir_fd)
            raise
        self.file = os.fdopen(fd, "w+b")
        self.identity = os.fstat(fd)

    def finish(self, keep):
        try:
            if keep:
                current = os.stat(self.path.name, dir_fd=self.dir_fd, follow_symlinks=False)
                self.identity = os.fstat(self.file.fileno())
                if not os.path.samestat(self.identity, current):
                    raise ValueError("output_replaced")
            self.file.close()
        finally:
            if not self.file.closed:
                self.file.close()
            try:
                if not keep:
                    status = os.stat(self.path.name, dir_fd=self.dir_fd, follow_symlinks=False)
                    if os.path.samestat(self.identity, status):
                        os.unlink(self.path.name, dir_fd=self.dir_fd)
            except FileNotFoundError:
                pass
            finally:
                os.close(self.dir_fd)

    def open_verified(self):
        """Reopen a finished capture only if it is still our original output."""
        fd = os.open(self.path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        try:
            current = os.fstat(fd)
            expected = self.identity
            changed = (current.st_size, current.st_mtime_ns, current.st_ctime_ns) != (
                expected.st_size,
                expected.st_mtime_ns,
                expected.st_ctime_ns,
            )
            if (
                not stat.S_ISREG(current.st_mode)
                or not os.path.samestat(expected, current)
                or changed
            ):
                raise ValueError("capture_changed")
            return os.fdopen(fd, "rb")
        except BaseException:
            os.close(fd)
            raise


class WavCapture:
    def __init__(self, destination, title):
        self.title = clean_title(title)
        self.frames = 0
        self.output = ExclusiveOutput(destination, ".wav")
        self.wav = wave.open(self.output.file, "wb")
        self.wav.setparams((CHANNELS, 2, PCM_RATE, 0, "NONE", "not compressed"))

    def write(self, data):
        total = self.frames + len(data) // FRAME_BYTES
        if total > MAX_WAV_FRAMES:
            raise ValueError("wave_limit")
        self.wav.writeframesraw(data)
        self.frames = total

    def finish(self, keep):
        successful = False
        try:
            self.wav.close()
            if keep and self.frames:
                if self.title:
                    self._metadata()
                self.output.file.flush()
                os.fsync(self.output.file.fileno())
                successful = True
        finally:
            self.output.finish(successful)
        return successful

    def _metadata(self):
        # RIFF LIST/INFO INAM metadata after the streamed data chunk.
        name = self.title.encode("utf-8") + b"\0"
        chunk = b"INFOINAM" + struct.pack("<I", len(name)) + name
        if len(name) % 2:
            chunk += b"\0"
        stream = self.output.file
        stream.seek(0, os.SEEK_END)
        stream.write(b"LIST" + struct.pack("<I", len(chunk)) + chunk)
        size = stream.tell()
        stream.seek(4)
        stream.write(struct.pack("<I", size - 8))


class Export:
    def __init__(self, source, destination, codec, bitrate, title):
        if codec not in {"mp3", "flac"} or bitrate not in BITRATES:
            raise ValueError("invalid_encoding")
        ffmpeg = shutil.which("ffmpeg")
        if ffmpeg is None:
            raise ValueError("ffmpeg_missing")
        encoder = (
            ["-c:a", "libmp3lame", "-b:a", f"{bitrate}k"] if codec == "mp3" else ["-c:a", "flac"]
        )
        with source.open_verified() as input_file:
            self.output = ExclusiveOutput(destination, f".{codec}")
            command = [
                ffmpeg,
                "-hide_banner",
                "-loglevel",
                "error",
                "-nostdin",
                "-protocol_whitelist",
                "fd",
                "-f",
                "wav",
                "-i",
                "fd:",
                "-map",
                "0:a:0",
                "-map_metadata",
                "-1",
                *encoder,
                "-metadata",
                f"title={clean_title(title)}",
                "-f",
                codec,
                "fd:",
            ]
            try:
                self.proc = subprocess.Popen(
                    command, stdin=input_file, stdout=self.output.file, stderr=subprocess.DEVNULL
                )
            except BaseException:
                self.output.finish(False)
                raise
        self.deadline = time.monotonic() + EXPORT_TIMEOUT

    def poll(self):
        code = self.proc.poll()
        if code is not None:
            self.output.finish(code == 0)
            return "complete" if code == 0 else "failed"
        if time.monotonic() >= self.deadline:
            self.cancel()
            return "timeout"
        return None

    def cancel(self):
        try:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=1.0)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait(timeout=3.0)
        finally:
            self.output.finish(False)
