"""Explicit Linux analog HDA output using a private ALSA configuration."""

import os
import re
import stat
import subprocess
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path

from .audio_pacing import PacedOutput
from .protocol import PCM_RATE

APLAY = Path("/usr/bin/aplay")
SYSFS = Path("/sys")
PROC_ASOUND = Path("/proc/asound")
SOUND_DEV = Path("/dev/snd")
PROC = Path("/proc")
ENDPOINT = re.compile(
    r"([0-9a-f]{4}:[0-9a-f]{2}:[0-9a-f]{2}\.[0-7])/([0-9]{1,2})/"
    r"([A-Za-z_][A-Za-z0-9_]{0,14})/([0-9]{1,2})"
)


def removable_pci(pci):
    for parent in (pci, *pci.parents):
        if parent == SYSFS / "devices":
            break
        for key, value in (("external_facing", "1"), ("removable", "removable")):
            try:
                if (parent / key).read_text().strip() == value:
                    return True
            except FileNotFoundError:
                pass
    return False


@dataclass(frozen=True)
class SpeakerEndpoint:
    pci: str
    card: int
    card_id: str
    device: int

    @classmethod
    def parse(cls, value):
        match = ENDPOINT.fullmatch(value)
        if not match:
            raise ValueError("speaker_endpoint")
        pci, card, card_id, device = match.groups()
        return cls(pci, int(card), card_id, int(device))

    def __str__(self):
        return f"{self.pci}/{self.card}/{self.card_id}/{self.device}"

    def validate(self):
        card_name = f"card{self.card}"
        pcm_name = f"pcmC{self.card}D{self.device}p"
        try:
            pci = (SYSFS / "bus/pci/devices" / self.pci).resolve(strict=True)
            card = (SYSFS / "class/sound" / card_name).resolve(strict=True)
            pcm = (SYSFS / "class/sound" / pcm_name).resolve(strict=True)
            node = (SOUND_DEV / pcm_name).lstat()
            char = f"{os.major(node.st_rdev)}:{os.minor(node.st_rdev)}"
            if not (
                stat.S_ISCHR(node.st_mode)
                and pci.is_relative_to(SYSFS / "devices")
                and (pci / "driver").resolve(strict=True) == SYSFS / "bus/pci/drivers/snd_hda_intel"
                and (pci / "class").read_text().strip() in {"0x040100", "0x040300"}
                and not removable_pci(pci)
                and card == pci / "sound" / card_name
                and pcm == card / pcm_name
                and (SYSFS / "dev/char" / char).resolve(strict=True) == pcm
                and (card / "id").read_text().strip() == self.card_id
            ):
                raise ValueError("speaker_endpoint")
            pcm_info = PROC_ASOUND / card_name / f"pcm{self.device}p/info"
            info = dict(
                line.split(":", 1) for line in pcm_info.read_text().splitlines() if ":" in line
            )
            valid = info.get("id", "").strip().lower().endswith(" analog")
        except (OSError, RuntimeError, UnicodeError):
            valid = False
        if not valid:
            raise ValueError("speaker_endpoint")
        return node


class SpeakerMonitor(PacedOutput):
    """Only send PCM after the child opens the validated playback node."""

    def __init__(self, endpoint):
        self.endpoint = endpoint
        self.node = endpoint.validate()
        config = f"pcm.cycles {{ type hw card {endpoint.card} device {endpoint.device} }}\n"
        self._start(config)

    def _start(self, config):
        super().__init__()
        self.xruns = 0
        self._stderr = b""
        self._busy = False
        self._check_at = 0.0
        self._blocked_since = None
        self._deadline = time.monotonic() + 2
        if not APLAY.is_file():
            raise ValueError("speaker_missing")
        self.temp = tempfile.TemporaryDirectory(prefix="cycles-speaker-", dir="/tmp")
        self.proc = None
        try:
            path = Path(self.temp.name) / "alsa.conf"
            path.write_text(config, encoding="ascii")
            self.proc = subprocess.Popen(
                [
                    APLAY,
                    "-N",
                    "-D",
                    "cycles",
                    "-t",
                    "raw",
                    "-f",
                    "S16_LE",
                    "-c",
                    "2",
                    "-r",
                    str(PCM_RATE),
                    "-F",
                    "20000",
                    "-B",
                    "80000",
                ],
                stdin=subprocess.PIPE,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
                env={"ALSA_CONFIG_PATH": str(path), "HOME": self.temp.name, "LC_ALL": "C"},
                bufsize=0,
            )
            os.set_blocking(self.proc.stdin.fileno(), False)
            os.set_blocking(self.proc.stderr.fileno(), False)
        except BaseException:
            self.close()
            raise

    def _read_errors(self):
        chunk = self.proc.stderr.read(4096)
        if chunk:
            text = self._stderr + chunk
            self._busy = self._busy or b"Device or resource busy" in text
            lines = text.split(b"\n")
            self.xruns += sum(b"underrun" in line for line in lines[:-1])
            self._stderr = lines[-1][-256:]

    def _check_route(self):
        current = self.endpoint.validate()
        if not os.path.samestat(current, self.node) or current.st_rdev != self.node.st_rdev:
            raise ValueError("speaker_endpoint")
        for fd in (PROC / str(self.proc.pid) / "fd").iterdir():
            try:
                opened = fd.stat()
            except FileNotFoundError:
                continue
            if os.path.samestat(opened, self.node) and opened.st_rdev == self.node.st_rdev:
                return True
        return False

    def _connect(self):
        # The pipe is writable once the validated endpoint has been opened.
        self.fd = os.dup(self.proc.stdin.fileno())

    def _fail(self, reason):
        self._discard()
        raise ValueError(reason)

    def _player_exited(self):
        self._read_errors()
        self._fail("speaker_busy" if self._busy else "speaker_failed")

    def _broken_pipe(self):
        self._player_exited()

    def _route_open(self):
        try:
            return self._check_route()
        except ValueError:
            self._fail("speaker_endpoint")
        except OSError:
            # An exiting player's descriptors cannot be listed.
            return False

    def pump(self, now):
        self._read_errors()
        if self.proc.poll() is not None:
            self._player_exited()
        if now >= self._check_at:
            if not self._route_open():
                if self.waiting and now < self._deadline:
                    return
                # A player that is exiting closes its node first. Give it a
                # moment, so that its own error is the one reported.
                try:
                    self.proc.wait(timeout=0.05)
                except subprocess.TimeoutExpired:
                    self._fail("speaker_endpoint")
                self._player_exited()
            self._check_at = now + 0.1
        super().pump(now)
        if not self.retry_at:
            self._blocked_since = None
        elif self._blocked_since is None:
            self._blocked_since = now
        elif now - self._blocked_since >= 2:
            self._fail("speaker_stalled")

    def close(self):
        try:
            if self.proc is not None:
                # Interrupt immediately to discard the player's queued audio.
                if self.proc.poll() is None:
                    self.proc.kill()
                try:
                    self.proc.wait(timeout=1)
                finally:
                    self.proc.stdin.close()
                    self.proc.stderr.close()
        finally:
            self._disconnect()
            self.temp.cleanup()
