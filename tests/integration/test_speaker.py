"""Desktop speaker checks with an isolated ALSA null sink."""

import json
import os
import sys
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from cycles_studio.audio_pacing import MONITOR_FRAMES, PacedOutput  # noqa: E402
from cycles_studio.audio_playback import APLAY, SpeakerMonitor  # noqa: E402
from tests.integration.test_desktop import (  # noqa: E402
    HAVE_QT,
    DesktopCase,
    EmulatorSession,
    FakeSession,
)

if HAVE_QT:
    from PySide6.QtCore import QEventLoop, Qt, QTimer
    from PySide6.QtTest import QTest


def run_event_loop(milliseconds):
    loop = QEventLoop()
    timer = QTimer()
    timer.setSingleShot(True)
    timer.setTimerType(Qt.TimerType.PreciseTimer)
    timer.timeout.connect(loop.quit)
    timer.start(milliseconds)
    loop.exec()


class NullSpeaker(SpeakerMonitor):
    def __init__(self):
        self._start("pcm.cycles { type null }\n")

    def _check_route(self):
        return True


@unittest.skipUnless(APLAY.is_file(), "requires ALSA aplay")
class DesktopSpeaker(DesktopCase):
    def open_speaker(self, window):
        jobs = []

        def open_null(_endpoint):
            speaker = NullSpeaker()
            jobs.append(speaker)
            self.addCleanup(speaker.close)
            return speaker

        window.controller.audio._speaker_factory = open_null
        left = Qt.MouseButton.LeftButton
        QTest.mouseClick(window.audio_button, left)
        lab = window.audio_lab
        lab.speaker_endpoint.setText("0000:00:1f.3/0/PCH/0")
        self.assertFalse(jobs)
        QTest.mouseClick(lab.enable, left)
        self.until(lambda: lab.engine.view.enabled, seconds=10)
        self.assertFalse(jobs)
        self.until(lab.start_speaker.isEnabled)
        QTest.mouseClick(lab.start_speaker, left)
        self.until(lambda: lab.engine.view.speaker_state == "playing", seconds=15)
        self.assertEqual(len(jobs), 1)
        return lab, jobs[0]

    def test_player_exit_is_reported_and_reaped(self):
        window = self.use_window(lambda path: FakeSession(path, audio=True))
        window.start("stock.zip")
        self.phase("ready")
        lab, speaker = self.open_speaker(window)
        speaker.proc.kill()
        self.until(lambda: lab.engine.view.speaker_error == "speaker_failed")
        self.assertTrue(lab.engine.view.enabled)
        self.assertEqual(lab.engine.view.speaker_state, "off")
        self.until(lambda: "player exited" in lab.speaker_status.text())
        view = lab.engine.view
        self.assertGreater(view.speaker_frames, 0)
        self.assertIn(f"{view.speaker_frames} frames submitted", lab.speaker_status.text())
        self.assertIn(f"{view.speaker_dropped} frames dropped", lab.speaker_status.text())
        self.assertIsNotNone(speaker.proc.returncode)
        self.assertFalse(Path(speaker.temp.name).exists())

    def use_lab(self):
        window = self.use_window(lambda path: FakeSession(path, audio=True))
        window.start("stock.zip")
        self.phase("ready")
        return window

    def test_stale_stop_button_never_starts_playback(self):
        lab, speaker = self.open_speaker(self.use_lab())
        left = Qt.MouseButton.LeftButton
        starts = []
        self.until(lab.stop_speaker.isEnabled)
        lab.timer.stop()  # the next GUI refresh has not happened yet
        speaker.proc.kill()
        self.until(lambda: lab.engine.view.speaker_error == "speaker_failed")
        factory = lab.engine._speaker_factory
        lab.engine._speaker_factory = lambda endpoint: starts.append(endpoint) or factory(endpoint)
        self.assertTrue(lab.stop_speaker.isEnabled())
        for _ in range(6):
            QTest.mouseClick(lab.stop_speaker, left)
        run_event_loop(200)
        self.assertEqual(starts, [])
        self.assertEqual(lab.engine.view.speaker_state, "off")
        self.assertIn("player exited", lab.speaker_status.text())
        # Only Start opens a new session, and it begins with clean counters.
        QTest.mouseClick(lab.start_speaker, left)
        self.assertIsNone(lab.engine.view.speaker_error)
        self.until(lambda: lab.engine.view.speaker_state == "playing", seconds=15)
        self.assertEqual(len(starts), 1)

    def test_rapid_clicks_keep_their_meaning(self):
        lab, first = self.open_speaker(self.use_lab())
        left = Qt.MouseButton.LeftButton
        for _ in range(4):
            QTest.mouseClick(lab.stop_speaker, left)
            run_event_loop(60)
        self.assertEqual(lab.engine.view.speaker_state, "off")
        self.assertIsNotNone(first.proc.poll())
        self.until(lab.start_speaker.isEnabled)
        for _ in range(2):
            QTest.mouseClick(lab.start_speaker, left)
        self.assertFalse(lab.start_speaker.isEnabled())
        self.until(lambda: lab.engine.view.speaker_state == "playing", seconds=15)

    def test_stop_and_close_while_start_is_pending(self):
        for action in ("stop", "close"):
            with self.subTest(action=action):
                lab = self.use_lab().open_audio_lab()
                entered, release, opened = threading.Event(), threading.Event(), []
                self.addCleanup(release.set)

                def open_slowly(_endpoint, entered=entered, release=release, opened=opened):
                    entered.set()
                    release.wait(5)
                    opened.append(NullSpeaker())
                    return opened[-1]

                lab.engine._speaker_factory = open_slowly
                lab.speaker_endpoint.setText("0000:00:1f.3/0/PCH/0")
                lab.enable.click()
                self.until(lab.start_speaker.isEnabled)
                lab.start_speaker.click()
                self.assertTrue(entered.wait(3))
                started = time.monotonic()
                lab.stop_speaker.click() if action == "stop" else lab.close()
                self.assertLess(time.monotonic() - started, 1)  # Qt did not wait for the player
                self.assertEqual(lab.engine.view.speaker_state, "stopping")
                release.set()
                self.until(lambda lab=lab: lab.engine.view.speaker_state == "off")
                self.assertEqual(len(opened), 1)
                self.assertEqual(opened[0].frames, 0)
                self.assertIsNotNone(opened[0].proc.returncode)
                self.assertFalse(Path(opened[0].temp.name).exists())
                self.close_window()

    def test_failure_counters_show_without_any_submitted_frame(self):
        lab = self.use_lab().open_audio_lab()
        players = []

        def open_null(_endpoint):
            players.append(NullSpeaker())
            self.addCleanup(players[-1].close)
            return players[-1]

        lab.speaker_endpoint.setText("0000:00:1f.3/0/PCH/0")
        lab.enable.click()
        self.until(lab.start_speaker.isEnabled)
        lab.engine._speaker_factory = lambda _endpoint: (_ for _ in ()).throw(
            ValueError("speaker_endpoint")
        )
        lab.start_speaker.click()
        self.until(lambda: "could not be verified" in lab.speaker_status.text())
        self.assertIn("0 frames submitted", lab.speaker_status.text())
        self.assertIn("0 frames dropped", lab.speaker_status.text())

        lab.engine._speaker_factory = open_null
        self.until(lab.start_speaker.isEnabled)
        with mock.patch.object(NullSpeaker, "feed", autospec=True) as feed:
            # One packet stays below the start threshold, so none is submitted.
            def feed_once(speaker, data):
                if not speaker.buffer and not speaker.waiting:
                    PacedOutput.feed(speaker, data[: 4 * MONITOR_FRAMES])

            feed.side_effect = feed_once
            lab.start_speaker.click()
            self.until(lambda: players and len(players[0].buffer) == 4 * MONITOR_FRAMES)
            players[0].proc.kill()
            self.until(lambda: "player exited" in lab.speaker_status.text())
        view = lab.engine.view
        self.assertEqual((view.speaker_frames, view.speaker_dropped), (0, MONITOR_FRAMES))
        for _ in range(2):
            self.assertIn("0 frames submitted", lab.speaker_status.text())
            self.assertIn(f"{MONITOR_FRAMES} frames dropped", lab.speaker_status.text())
            run_event_loop(250)  # the counters stay until an explicit restart
        lab.start_speaker.click()
        self.assertNotIn("dropped", lab.speaker_status.text())
        self.until(lambda: lab.engine.view.speaker_state == "playing", seconds=15)
        self.until(lambda: "· 0 frames dropped" in lab.speaker_status.text())

    def test_explicit_speaker_start_and_escape_cleanup(self):
        window = self.use_window(lambda path: FakeSession(path, audio=True))
        window.start("stock.zip")
        self.phase("ready")
        lab, speaker = self.open_speaker(window)
        self.assertGreater(lab.engine.view.speaker_frames, 0)
        self.assertGreater(lab.engine.view.peaks[0], 0)
        self.assertIsNone(speaker.proc.poll())
        QTest.keyClick(lab, Qt.Key.Key_Escape)
        self.until(lambda: not lab.engine.view.enabled)
        self.assertEqual(lab.engine.view.speaker_state, "off")
        self.assertIsNotNone(speaker.proc.poll())
        self.assertFalse(Path(speaker.temp.name).exists())


@unittest.skipUnless(
    APLAY.is_file()
    and os.environ.get("CYCLES_STOCK")
    and os.environ.get("CYCLES_SPEAKER_TEST") == "1",
    "set CYCLES_STOCK and CYCLES_SPEAKER_TEST=1 for isolated stock playback",
)
class DesktopSpeakerStock(DesktopCase):
    def test_stock_pcm_to_isolated_alsa_null(self):
        window = self.use_window(lambda path: EmulatorSession(path, execution="bounded-idle"))
        window.start(os.environ["CYCLES_STOCK"])
        self.phase("ready", seconds=1850)
        lab, player = DesktopSpeaker.open_speaker(self, window)
        left = Qt.MouseButton.LeftButton
        QTest.mouseClick(window.buttons["PLAY"], left)
        self.until(lambda: window.buttons["PLAY"].lit, seconds=30)
        self.until(lambda: max(lab.engine.view.peaks) > 0, seconds=15)
        run_event_loop(1000)
        before = lab.engine.view
        started = time.monotonic()
        run_event_loop(5000)
        elapsed = time.monotonic() - started
        after = lab.engine.view
        frames = after.speaker_frames - before.speaker_frames
        print(
            json.dumps(
                {
                    "seconds": elapsed,
                    "speaker_pcm_frames": frames,
                    "speaker_pcm_rate": frames / elapsed,
                    "speaker_pacing_gaps": after.speaker_underruns - before.speaker_underruns,
                    "speaker_alsa_underruns": after.speaker_xruns - before.speaker_xruns,
                    "speaker_dropped": after.speaker_dropped - before.speaker_dropped,
                    "guest_dropped": after.worker_dropped - before.worker_dropped,
                    "host_dropped": after.host_dropped - before.host_dropped,
                }
            ),
            flush=True,
        )
        self.assertGreaterEqual(frames, 96000)
        self.assertTrue(window.buttons["PLAY"].lit)
        self.assertIsNone(after.speaker_error)
        self.assertIsNone(player.proc.poll())
        QTest.mouseClick(lab.stop_speaker, left)
        self.until(lambda: lab.engine.view.speaker_state == "off")
        self.assertIsNotNone(player.proc.poll())
        self.assertFalse(Path(player.temp.name).exists())
        window.stop()
        self.phase("stopped", seconds=85)
        report = window.view.report
        self.assertTrue(report.graceful and report.workspace_removed)
        self.assertTrue(report.source_unchanged and report.copy_unchanged)
