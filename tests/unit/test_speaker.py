"""Speaker endpoint validation and player handling without a hardware route.

Endpoint tests use a synthetic sysfs tree and stat data. Player tests run
the real aplay on ALSA's null or file PCM, or a script that only exits.
"""

import os
import signal
import stat
import struct
import sys
import tempfile
import threading
import time
import unittest
import wave
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from cycles_studio import audio_playback as playback  # noqa: E402
from cycles_studio.adapter import PcmBlock  # noqa: E402
from cycles_studio.audio import AudioEngine  # noqa: E402
from cycles_studio.audio_pacing import (  # noqa: E402
    MONITOR_FRAMES,
    MONITOR_INTERVAL,
    MONITOR_LIMIT,
    MONITOR_START,
)
from cycles_studio.audio_playback import APLAY, SpeakerEndpoint, SpeakerMonitor  # noqa: E402

NULL = "pcm.cycles { type null }\n"


def ramp(frames, start=0):
    """Stereo PCM in which every frame within 30,000 is distinct and nonzero."""
    return b"".join(
        struct.pack("<hh", 1 + i % 30000, -1 - i % 30000) for i in range(start, start + frames)
    )


def wait_for(predicate, seconds=6):
    end = time.monotonic() + seconds
    while not predicate() and time.monotonic() < end:
        time.sleep(0.005)
    if not predicate():
        raise AssertionError("speaker condition timed out")


class PrivateSpeaker(SpeakerMonitor):
    """The real monitor and player on a PCM that is not a device."""

    routed = True

    def __init__(self, config=NULL):
        self._start(config)

    def _check_route(self):
        return self.routed


class SpeakerRouting(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="cycles-speakertest-", dir="/tmp")
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.sysfs = root / "sys"
        self.proc = root / "proc"
        self.dev = root / "dev/snd"
        self.endpoint = SpeakerEndpoint.parse("0000:00:1f.3/2/PCH/0")
        self.pci = self.sysfs / "devices/pci0000:00/0000:00:1f.3"
        self.card = self.pci / "sound/card2"
        self.pcm = self.card / "pcmC2D0p"
        self.pcm.mkdir(parents=True)
        (self.pci / "class").write_text("0x040300\n")
        (self.card / "id").write_text("PCH\n")
        driver = self.sysfs / "bus/pci/drivers/snd_hda_intel"
        driver.mkdir(parents=True)
        (self.pci / "driver").symlink_to(driver)
        for alias, target in (
            ("bus/pci/devices/0000:00:1f.3", self.pci),
            ("class/sound/card2", self.card),
            ("class/sound/pcmC2D0p", self.pcm),
            ("dev/char/116:42", self.pcm),
        ):
            link = self.sysfs / alias
            link.parent.mkdir(parents=True, exist_ok=True)
            link.symlink_to(target)
        self.info = self.proc / "asound/card2/pcm0p/info"
        self.info.parent.mkdir(parents=True)
        self.info.write_text("card: 2\nid: ALC Analog\n")
        self.node = SimpleNamespace(
            st_mode=stat.S_IFCHR,
            st_dev=1,
            st_ino=10,
            st_rdev=os.makedev(116, 42),
        )
        self.enterContext(
            patch.multiple(
                playback,
                SYSFS=self.sysfs,
                PROC_ASOUND=self.proc / "asound",
                PROC=self.proc,
                SOUND_DEV=self.dev,
            )
        )
        lstat = Path.lstat

        def fixture_lstat(path, *args, **kwargs):
            if path == self.dev / "pcmC2D0p":
                return self.node
            return lstat(path, *args, **kwargs)

        self.enterContext(patch.object(Path, "lstat", fixture_lstat))

    def test_explicit_analog_hda_only(self):
        self.assertIs(self.endpoint.validate(), self.node)
        self.info.write_text("id: HDMI 0\n")
        with self.assertRaisesRegex(ValueError, "speaker_endpoint"):
            self.endpoint.validate()

    def test_wrong_card_rejected_before_pcm_info_read(self):
        alt = self.sysfs / "devices/usb1/sound/card2"
        alt.mkdir(parents=True)
        sound_link = self.sysfs / "class/sound/card2"
        sound_link.unlink()
        sound_link.symlink_to(alt)
        read = Path.read_text

        def fixture_read_text(path, *args, **kwargs):
            self.assertNotEqual(path, self.info)
            return read(path, *args, **kwargs)

        with patch.object(Path, "read_text", fixture_read_text):
            with self.assertRaisesRegex(ValueError, "speaker_endpoint"):
                self.endpoint.validate()

    def test_missing_selected_device_fails_without_launch(self):
        (self.sysfs / "class/sound/pcmC2D0p").unlink()
        with (
            patch.object(playback.subprocess, "Popen") as launch,
            self.assertRaisesRegex(ValueError, "speaker_endpoint"),
        ):
            SpeakerMonitor(self.endpoint)
        launch.assert_not_called()

    def test_removable_pci_route_is_rejected(self):
        (self.pci.parent / "external_facing").write_text("1\n")
        with self.assertRaisesRegex(ValueError, "speaker_endpoint"):
            self.endpoint.validate()

    def test_only_the_opened_selected_pcm_node_authorizes_writes(self):
        child = self.proc / "123/fd"
        child.mkdir(parents=True)
        selected = child / "6"
        selected.touch()
        monitor = SpeakerMonitor.__new__(SpeakerMonitor)
        monitor.endpoint = self.endpoint
        monitor.node = self.node
        monitor.proc = SimpleNamespace(pid=123)
        actual_stat = Path.stat

        def fixture_stat(path, *args, **kwargs):
            if path == selected:
                return self.node
            return actual_stat(path, *args, **kwargs)

        self.assertFalse(monitor._check_route())
        with patch.object(Path, "stat", fixture_stat):
            self.assertTrue(monitor._check_route())
        (self.card / "id").write_text("Changed\n")
        with self.assertRaisesRegex(ValueError, "speaker_endpoint"):
            monitor._check_route()

    def test_rejects_unqualified_or_injected_endpoint(self):
        for value in ("default", "hw:0", "0000:00:1f.3/0/default;include/0"):
            with self.subTest(value=value), self.assertRaisesRegex(ValueError, "speaker_endpoint"):
                SpeakerEndpoint.parse(value)


@unittest.skipUnless(APLAY.is_file(), "requires ALSA aplay")
class SpeakerPlayer(unittest.TestCase):
    def open(self, config=NULL):
        speaker = PrivateSpeaker(config)
        self.addCleanup(speaker.close)
        return speaker

    def drive(self, speaker, until, seconds=6):
        end = time.monotonic() + seconds
        while not until():
            self.assertLess(time.monotonic(), end, "speaker condition timed out")
            now = time.monotonic()
            speaker.pump(now)
            time.sleep(min(0.005, speaker.wait_time(now)))

    def playing(self):
        speaker = self.open()
        self.drive(speaker, lambda: not speaker.waiting)
        speaker.feed(ramp(MONITOR_START))
        self.drive(speaker, lambda: speaker.frames)
        return speaker

    def assertFails(self, speaker, reason, seconds=6):
        with self.assertRaises(ValueError) as caught:
            self.drive(speaker, lambda: False, seconds)
        self.assertEqual(str(caught.exception), reason)

    def test_pcm_is_exact_through_the_real_player(self):
        with tempfile.TemporaryDirectory(prefix="cycles-speakertest-", dir="/tmp") as folder:
            sink = Path(folder) / "sink.data"
            speaker = self.open(
                f'pcm.cycles {{ type file slave.pcm {{ type null }} file "{sink}" format raw }}\n'
            )
            self.drive(speaker, lambda: not speaker.waiting)
            data = ramp(2 * MONITOR_START)
            speaker.feed(data)
            # Trailing silence pushes the last packet through the player.
            self.drive(speaker, lambda: sink.exists() and sink.stat().st_size >= len(data))
            self.assertEqual(sink.read_bytes()[: len(data)], data)
            self.assertEqual((speaker.frames, speaker.dropped), (2 * MONITOR_START, 0))

    def test_stalled_player_ends_in_bounded_time(self):
        speaker = self.playing()
        os.kill(speaker.proc.pid, signal.SIGSTOP)
        started = time.monotonic()
        with self.assertRaisesRegex(ValueError, "speaker_stalled"):
            while time.monotonic() - started < 6:
                speaker.feed(ramp(MONITOR_FRAMES))
                speaker.pump(time.monotonic())
                self.assertLessEqual(len(speaker.buffer), 4 * MONITOR_LIMIT)
                time.sleep(0.01)
        speaker.close()
        self.assertEqual(speaker.proc.returncode, -signal.SIGKILL)
        self.assertLess(time.monotonic() - started, 5)

    def test_lost_route_stops_writing(self):
        speaker = self.playing()
        speaker.feed(ramp(MONITOR_START))
        speaker.routed = False
        speaker._check_at = 0.0
        queued = len(speaker.buffer) // 4
        self.assertGreater(queued, 0)
        sent, dropped = speaker.frames, speaker.dropped
        with patch.object(os, "write") as write:
            self.assertFails(speaker, "speaker_endpoint")
        write.assert_not_called()
        self.assertEqual(speaker.frames, sent)
        self.assertEqual(speaker.dropped, dropped + queued)

    def test_player_exit_counts_queued_frames_once(self):
        for checked_first in (True, False):
            with self.subTest(checked_first=checked_first):
                speaker = self.playing()
                speaker.feed(ramp(MONITOR_START))
                queued, dropped = len(speaker.buffer) // 4, speaker.dropped
                speaker.proc.kill()
                os.waitid(os.P_PID, speaker.proc.pid, os.WEXITED | os.WNOWAIT)
                if checked_first:
                    self.assertFails(speaker, "speaker_failed")
                else:  # the exit is first seen by a write
                    with (
                        patch.object(speaker.proc, "poll", return_value=None),
                        self.assertRaisesRegex(ValueError, "speaker_failed"),
                    ):
                        speaker._check_at = float("inf")
                        speaker.pump(speaker.next_tick + 0.001)
                self.assertEqual(speaker.dropped, dropped + queued)

    def test_partial_batch_failure_counts_the_delivered_packet(self):
        """A catch-up batch whose second write finds the pipe closed."""
        speaker = self.open()
        self.drive(speaker, lambda: not speaker.waiting)
        speaker.feed(ramp(MONITOR_START))
        real, calls = os.write, []

        def write(fd, data):
            calls.append(len(data))
            if len(calls) == 2:
                raise BrokenPipeError
            return real(fd, data)

        speaker._check_at = float("inf")
        with (
            patch.object(os, "write", write),
            self.assertRaisesRegex(ValueError, "speaker_failed"),
        ):
            speaker.pump(speaker.next_tick + 1.25 * MONITOR_INTERVAL)
        self.assertEqual(len(calls), 2)
        expected = (MONITOR_FRAMES, MONITOR_START - MONITOR_FRAMES)
        self.assertEqual((speaker.frames, speaker.dropped), expected)
        speaker.close()
        self.assertEqual((speaker.frames, speaker.dropped), expected)

    def test_failure_while_buffering_counts_only_dropped_frames(self):
        speaker = self.open()
        self.drive(speaker, lambda: not speaker.waiting)
        speaker.feed(ramp(MONITOR_FRAMES))
        speaker.proc.kill()
        os.waitid(os.P_PID, speaker.proc.pid, os.WEXITED | os.WNOWAIT)
        self.assertFails(speaker, "speaker_failed")
        self.assertEqual((speaker.frames, speaker.dropped), (0, MONITOR_FRAMES))

    def test_exit_between_poll_and_route_check_keeps_its_reason(self):
        """The fd list of an exited, unreaped player cannot be read."""
        for text, reason in (
            ("audio open error: Device or resource busy", "speaker_busy"),
            ("audio open error: Permission denied", "speaker_failed"),
        ):
            with self.subTest(reason=reason), tempfile.TemporaryDirectory(dir="/tmp") as folder:
                player = Path(folder) / "player"
                player.write_text(f'#!/bin/sh\necho "aplay: main:850: {text}" >&2\nexit 1\n')
                player.chmod(0o700)
                node = os.stat(os.devnull)
                with patch.object(playback, "APLAY", player):
                    speaker = self.open()
                speaker.endpoint = SimpleNamespace(validate=lambda node=node: node)
                speaker.node = node
                speaker._check_route = lambda s=speaker: SpeakerMonitor._check_route(s)
                os.waitid(os.P_PID, speaker.proc.pid, os.WEXITED | os.WNOWAIT)
                # The first poll just misses the exit. Later ones see it.
                with (
                    patch.object(speaker.proc, "poll", side_effect=[None, 1, 1]),
                    self.assertRaises(ValueError) as caught,
                ):
                    speaker.pump(time.monotonic())
                    speaker.pump(time.monotonic())
                self.assertEqual(str(caught.exception), reason)

    def test_alsa_underruns_are_counted_across_reads(self):
        speaker = PrivateSpeaker.__new__(PrivateSpeaker)
        speaker.xruns, speaker._stderr, speaker._busy = 0, b"", False
        chunks = iter((b"Playing raw data\nunder", b"run!!! (at least 1.0 ms long)\n", None))
        speaker.proc = SimpleNamespace(stderr=SimpleNamespace(read=lambda _size: next(chunks)))
        for expected in (0, 1, 1):
            speaker._read_errors()
            self.assertEqual(speaker.xruns, expected)

    def test_failure_keeps_capture_and_final_counters(self):
        speakers = []

        def factory(_endpoint):
            speakers.append(self.open())
            return speakers[-1]

        engine = AudioEngine(speaker_factory=factory)
        with tempfile.TemporaryDirectory(prefix="cycles-speakertest-", dir="/tmp") as folder:
            target = Path(folder) / "take.wav"
            try:
                engine.enable()
                wait_for(lambda: engine.view.enabled)
                engine.request("record", target, "")
                engine.request("speaker", object())
                wait_for(lambda: engine.view.speaker_state == "buffering")
                for index in range(8):
                    block = ramp(MONITOR_FRAMES, index * MONITOR_FRAMES)
                    engine.feed(engine.stream, PcmBlock(index * MONITOR_FRAMES, 0, block))
                wait_for(lambda: engine.view.speaker_state == "playing")
                speakers[0].proc.kill()
                wait_for(lambda: engine.view.speaker_error == "speaker_failed")
                view = engine.view
                self.assertEqual(view.speaker_state, "off")
                self.assertEqual(
                    view.speaker_frames + view.speaker_dropped, 8 * MONITOR_FRAMES, view
                )
                block = ramp(MONITOR_FRAMES, 8 * MONITOR_FRAMES)
                engine.feed(engine.stream, PcmBlock(8 * MONITOR_FRAMES, 0, block))
                engine.request("end_record")
                wait_for(lambda: engine.view.capture_name == target.name)
                with wave.open(str(target), "rb") as result:
                    self.assertEqual(result.readframes(10**6), ramp(9 * MONITOR_FRAMES))
                # A new start begins with clean counters and no earlier audio.
                engine.request("speaker", object())
                wait_for(lambda: engine.view.speaker_state == "buffering")
                self.assertFalse(speakers[1].buffer)
                self.assertIsNone(engine.view.speaker_error)
                self.assertEqual((engine.view.speaker_frames, engine.view.speaker_dropped), (0, 0))
            finally:
                engine.close()
                wait_for(lambda: engine.closed)
        for speaker in speakers:
            self.assertIsNotNone(speaker.proc.returncode)
            self.assertFalse(Path(speaker.temp.name).exists())


class ScriptedSpeaker:
    """Only the interface the engine uses. No player and no PCM."""

    def __init__(self):
        self.waiting = False
        self.frames = self.underruns = self.xruns = self.dropped = 0
        self.failure = self.close_failure = None
        self.closed = 0

    def wait_time(self, now):
        return 0.005

    def feed(self, data):
        pass

    def pump(self, now):
        if self.failure:
            raise ValueError(self.failure)

    def close(self):
        self.closed += 1
        if self.close_failure:
            raise self.close_failure


class SpeakerRequests(unittest.TestCase):
    """Start and stop intentions against the asynchronous engine state."""

    def setUp(self):
        self.opened = []
        self.entered, self.release = threading.Event(), threading.Event()
        self.release.set()
        self.engine = AudioEngine(speaker_factory=self.open)
        self.addCleanup(self.finish)
        self.engine.enable()
        wait_for(lambda: self.engine.view.enabled)

    def finish(self):
        self.release.set()
        self.engine.close()
        wait_for(lambda: self.engine.closed)
        self.assertEqual(self.engine.view.speaker_state, "off")
        for _, speaker in self.opened:
            self.assertEqual(speaker.closed, 1)

    def open(self, endpoint):
        self.entered.set()
        self.release.wait(5)
        speaker = ScriptedSpeaker()
        self.opened.append((endpoint, speaker))
        return speaker

    def state(self, state):
        wait_for(lambda: self.engine.view.speaker_state == state)

    def start(self):
        self.assertTrue(self.engine.request("speaker", "A"))
        self.state("buffering")
        return self.opened[-1][1]

    def test_stop_is_idempotent_and_never_starts(self):
        for _ in range(20):
            self.assertTrue(self.engine.request("speaker", None))
        self.assertEqual(self.engine.view.speaker_state, "off")
        self.start()
        for _ in range(20):
            self.assertTrue(self.engine.request("speaker", None))
        self.state("off")
        time.sleep(0.05)
        self.assertEqual(len(self.opened), 1)

    def test_repeated_start_opens_one_session(self):
        self.release.clear()
        self.assertTrue(self.engine.request("speaker", "A"))
        self.assertEqual(self.engine.view.speaker_state, "starting")
        for _ in range(20):
            self.assertFalse(self.engine.request("speaker", "B"))
        self.release.set()
        self.state("buffering")
        self.opened[0][1].failure = "speaker_failed"
        self.state("off")
        time.sleep(0.05)
        self.assertEqual([endpoint for endpoint, _ in self.opened], ["A"])

    def test_stop_while_the_player_is_opening(self):
        self.release.clear()
        self.engine.request("speaker", "A")
        self.assertTrue(self.entered.wait(2))
        self.engine.request("speaker", None)
        self.assertEqual(self.engine.view.speaker_state, "stopping")
        self.assertFalse(self.engine.request("speaker", "B"))
        self.release.set()
        self.state("off")
        self.assertEqual([speaker.closed for _, speaker in self.opened], [1])

    def test_stop_disable_or_close_cancels_an_unopened_start(self):
        for cancel in (
            lambda: self.engine.request("speaker", None),
            self.engine.disable,
            self.engine.close,
        ):
            self.engine.enable()
            wait_for(lambda: self.engine.view.enabled)
            # Holding the lock keeps the audio thread from seeing the start.
            with self.engine._lock:
                self.assertTrue(self.engine.request("speaker", "A"))
                cancel()
            # An opened player would appear here, even if it was closed again.
            self.assertFalse(self.entered.wait(0.2))
            self.state("off")
            self.assertEqual(self.opened, [])

    def test_stop_is_accepted_when_the_request_queue_is_full(self):
        self.start()
        with self.engine._lock:
            while self.engine.request("cancel_export"):
                pass
            self.assertTrue(self.engine.request("speaker", None))
        self.state("off")

    def test_failure_is_final_until_an_explicit_restart(self):
        speaker = self.start()
        speaker.dropped = 960
        speaker.close_failure = OSError("synthetic")
        speaker.failure = "speaker_stalled"
        self.state("off")
        view = self.engine.view
        # A cleanup problem is reported next to the original reason.
        self.assertEqual(view.speaker_error, "speaker_stalled")
        self.assertEqual(view.notice, "audio_cleanup_failed")
        self.assertEqual((view.speaker_frames, view.speaker_dropped), (0, 960))
        self.engine.request("speaker", None)
        time.sleep(0.05)
        self.assertEqual(self.engine.view.speaker_dropped, 960)
        self.start()
        view = self.engine.view
        self.assertEqual((view.speaker_error, view.speaker_dropped), (None, 0))
        self.assertEqual(len(self.opened), 2)
