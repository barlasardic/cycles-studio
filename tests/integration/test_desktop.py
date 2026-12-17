"""Desktop tests. Only the explicitly opted-in case starts a stock guest."""

import importlib.util
import json
import os
import shutil
import struct
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import wave
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))
HAVE_QT = importlib.util.find_spec("PySide6") is not None

from cycles_studio import errors  # noqa: E402
from cycles_studio.adapter import (  # noqa: E402
    Advance,
    EmulatorSession,
    LcdFrame,
    PcmBlock,
    Progress,
    Ready,
    State,
    StopReport,
)
from cycles_studio.panel import PROFILE_PATH, PanelController, read_profile  # noqa: E402

if HAVE_QT:
    from PySide6.QtCore import QEvent, QEventLoop, QPoint, Qt, QTimer
    from PySide6.QtGui import QKeyEvent
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication

    from cycles_studio.desktop import KEY_SHORTCUTS, Instrument


class FakeSession:
    """Scripted transport for testing thread ownership and widget behavior."""

    def __init__(self, path, *, boot=None, flow=None, reject=None, integrity=True, audio=False):
        self.owner = threading.get_ident()
        self.path = path
        self.calls = []
        self.state = State.IDLE
        self.error = None
        self.ms = 0
        self.read_frames = 0
        self.audio = audio
        self.pcm_calls = 0
        self.boot = boot
        self.flow = flow
        self.reject = reject
        self.integrity = integrity

    def _call(self, *args):
        assert self.owner == threading.get_ident()
        self.calls.append(args)

    def start(self, progress, cancel):
        self._call("start")
        progress(Progress("ladder", 0.5))
        if self.boot is not None:
            while not self.boot.wait(0.005):
                if cancel():
                    self.state = State.STOPPED
                    raise errors.Cancelled()
        self.state = State.READY
        return Ready(True, "ok", 0, 1)

    def advance(self, ms):
        assert self.owner == threading.get_ident()
        if self.flow is not None:
            self.flow.wait(5)
        time.sleep(0.003)
        self.ms += ms
        return Advance(self.ms, 1, ms * 48 if self.audio else 0, False)

    def pcm(self, max_frames=48000):
        assert self.owner == threading.get_ident()
        self.pcm_calls += 1
        count = min(max_frames, self.ms * 48 - self.read_frames)
        block = PcmBlock(self.read_frames, 0, struct.pack("<hh", 6000, -4000) * count)
        self.read_frames += count
        return block

    def lcd(self):
        return LcdFrame(1, 0, b"\x80" + bytes(1023))

    def leds(self):
        return frozenset((4, 17))

    def stop(self):
        self._call("stop")
        self.state = State.STOPPED
        return StopReport(True, True, 0, True, self.integrity, True)

    def press(self, label, *, velocity=None):
        self._call("press", label, velocity)
        if label == self.reject:
            raise errors.LimitExceeded()

    def release(self, label):
        self._call("release", label)

    def turn(self, encoder, detents):
        self._call("turn", encoder, detents)


@unittest.skipUnless(HAVE_QT and PROFILE_PATH.is_file(), "needs optional Qt and the P01 profile")
class DesktopCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setQuitOnLastWindowClosed(False)

    def use_window(self, factory):
        controller = PanelController(factory)
        self.window = Instrument(read_profile(), controller)
        self.window.show()
        self.addCleanup(self.close_window)
        return self.window

    def close_window(self):
        if hasattr(self, "flow"):
            self.flow.set()
        self.window.close()
        self.until(
            lambda: self.window.controller.closed and not self.window.isVisible(), seconds=60
        )

    def until(self, predicate, seconds=3):
        end = time.monotonic() + seconds
        while not predicate() and time.monotonic() < end:
            QTest.qWait(10)
        self.assertTrue(predicate(), "desktop condition did not arrive before the deadline")

    def phase(self, phase, seconds=3):
        self.until(lambda: self.window.view.phase in (phase, "failed"), seconds)
        self.assertEqual(self.window.view.phase, phase, self.window.view.error)


class DesktopOffscreen(DesktopCase):
    def use_fake(self, **options):
        self.sessions = []

        def factory(path):
            guest = FakeSession(path, **options)
            self.sessions.append(guest)
            return guest

        return self.use_window(factory)

    def test_fast_worker_is_paced(self):
        window = self.use_fake()
        window.start("stock.zip")
        self.phase("ready")
        guest = self.sessions[0]
        started = time.monotonic()
        target = guest.ms + 240
        self.until(lambda: guest.ms >= target)
        self.assertGreaterEqual(time.monotonic() - started, 0.180)

    def test_layout_profile_and_lcd_pixels(self):
        window = self.use_fake()
        profile = window.profile
        self.assertEqual(len(window.buttons), 38)
        self.assertEqual(len(window.encoders), 16)
        self.assertEqual(set(KEY_SHORTCUTS), set(window.buttons))
        self.assertEqual(len(set(KEY_SHORTCUTS.values())), 38)
        self.assertEqual(
            {key.led_id: label for label, key in window.buttons.items() if key.led_id is not None},
            profile.leds,
        )
        self.assertEqual(profile.encoders[-1], (16, "VOLUME"))
        pitch_id = next(number for number, label in profile.encoders if label == "PITCH")
        self.assertIs(window.encoders[pitch_id], window.buttons["PITCH"])
        for group in (profile.trigs, profile.pads):
            centers = [window.buttons[label].geometry().center() for label in group]
            self.assertEqual(len({point.y() for point in centers}), 1)
            self.assertEqual(
                [point.x() for point in centers], sorted(point.x() for point in centers)
            )
        for width, height in ((760, 600), (1140, 700)):
            window.resize(width, height)
            QTest.qWait(20)
            for widget in (*window.buttons.values(), *window.encoders.values(), window.screen):
                self.assertTrue(widget.isVisible())
                center = widget.mapTo(window, widget.rect().center())
                self.assertTrue(window.rect().contains(center))
        self.assertFalse(window.buttons["PLAY"].isEnabled())
        self.assertIsNone(window.screen.image)
        window.start("stock.zip")
        self.phase("ready")
        self.assertNotEqual(window.screen.image.pixel(0, 0), window.screen.image.pixel(1, 0))
        self.assertEqual(window.screen.image.pixel(1, 0), window.screen.image.pixel(0, 1))
        self.assertTrue(window.buttons["T1"].lit)
        self.assertFalse(window.buttons["T2"].lit)
        window.resize(760, 600)
        QTest.qWait(20)
        rendered = window.screen.grab().toImage()
        x = (window.screen.width() - 128) // 2
        y = (window.screen.height() - 64) // 2
        self.assertEqual(rendered.pixel(x, y), window.screen.image.pixel(0, 0))

    def test_pitch_click_drag_hold_and_focus_release(self):
        window = self.use_fake()
        window.start("stock.zip")
        self.phase("ready")
        pitch = window.buttons["PITCH"]
        guest = self.sessions[0]
        left = Qt.MouseButton.LeftButton
        center = pitch.rect().center()

        QTest.mouseClick(pitch, left, pos=center)
        self.until(lambda: ("release", "PITCH") in guest.calls)
        self.assertEqual(guest.calls[1:], [("press", "PITCH", None), ("release", "PITCH")])

        QTest.mousePress(pitch, left, pos=center)
        moved = center - QPoint(0, round(pitch.height() * 0.22))
        QTest.mouseMove(pitch, moved)
        QTest.mouseRelease(pitch, left, pos=moved)
        self.until(lambda: len(guest.calls) == 4)
        self.assertEqual(guest.calls[-1], ("turn", pitch.number, 1))

        QTest.mousePress(pitch, left, pos=center)
        self.until(lambda: pitch.property("held"))
        QTest.keyClick(pitch, Qt.Key.Key_Up)
        self.app.sendEvent(window, QEvent(QEvent.Type.WindowDeactivate))
        self.assertFalse(pitch.property("held"))
        QTest.mouseRelease(pitch, left, pos=center)
        self.until(lambda: len(guest.calls) == 7)
        self.assertEqual(
            guest.calls[4:],
            [
                ("press", "PITCH", None),
                ("turn", pitch.number, 1),
                ("release", "PITCH"),
            ],
        )

    def test_modeless_audio_capture_and_escape_stops_pcm(self):
        window = self.use_fake(audio=True)
        window.start("stock.zip")
        self.phase("ready")
        guest = self.sessions[0]
        QTest.mouseClick(window.audio_button, Qt.MouseButton.LeftButton)
        lab = window.audio_lab
        self.assertTrue(lab.isVisible())
        self.assertFalse(lab.isModal())
        lab.title.setFocus()
        lab.title.setText("Qt synthetic")
        QTest.keyClick(lab.title, Qt.Key.Key_Return)
        self.assertEqual(guest.pcm_calls, 0)
        self.assertIsNone(lab.picker)
        QTest.mouseClick(lab.enable, Qt.MouseButton.LeftButton)
        self.until(lambda: lab.engine.view.frames > 0)
        with tempfile.TemporaryDirectory(prefix="cycles-desktop-audio-", dir="/tmp") as folder:
            output = Path(folder) / "capture.wav"
            self.assertTrue(lab.begin_capture(output))
            self.until(lambda: lab.engine.view.capture_frames >= 4096)
            QTest.mouseClick(window.buttons["T1"], Qt.MouseButton.LeftButton)
            self.until(lambda: ("release", "T1") in guest.calls)
            QTest.keyClick(lab, Qt.Key.Key_Escape)
            self.until(
                lambda: not lab.engine.view.enabled and lab.engine.view.capture_name is not None
            )
            self.assertFalse(lab.isVisible())
            self.assertFalse(lab.timer.isActive())
            self.assertFalse(lab.begin_capture(Path(folder) / "hidden.wav"))
            count = guest.pcm_calls
            QTest.qWait(125)
            self.assertEqual(guest.pcm_calls, count)
            with wave.open(str(output), "rb") as recording:
                self.assertEqual(recording.getparams()[:3], (2, 2, 48000))
                self.assertGreaterEqual(recording.getnframes(), 4096)

    def test_held_combo_repeat_release_outside_focus_and_rotation(self):
        window = self.use_fake()
        window.start("stock.syx")
        self.phase("ready")
        window.velocity.setValue(29)
        key = Qt.Key
        left = Qt.MouseButton.LeftButton
        pad = window.buttons["T1"]
        QTest.keyPress(window, key.Key_Shift)
        QTest.mousePress(pad, left)
        self.assertTrue(window.buttons["FUNCTION"].property("held"))
        self.assertTrue(pad.property("held"))
        repeat = QKeyEvent(
            QEvent.Type.KeyPress, key.Key_Shift, Qt.KeyboardModifier.NoModifier, "", True
        )
        self.app.sendEvent(window, repeat)
        QTest.mouseRelease(pad, left, pos=QPoint(-4, -4))
        QTest.keyRelease(window, key.Key_Shift)
        self.assertFalse(pad.property("held"))
        self.assertFalse(window.buttons["FUNCTION"].property("held"))
        play = window.buttons["PLAY"]
        play.setFocus()
        QTest.keyPress(play, key.Key_Space)
        self.assertTrue(play.property("held"))
        window.encoders[16].setFocus()
        self.assertFalse(play.property("held"))
        QTest.keyClick(window.encoders[16], key.Key_Up)
        QTest.keyPress(window, key.Key_F11)
        self.app.sendEvent(window, QEvent(QEvent.Type.WindowDeactivate))
        self.assertFalse(window.buttons["PITCH"].property("held"))
        guest = self.sessions[0]
        self.until(lambda: ("release", "PITCH") in guest.calls)
        self.assertEqual(
            guest.calls[1:],
            [
                ("press", "FUNCTION", None),
                ("press", "T1", 29),
                ("release", "T1"),
                ("release", "FUNCTION"),
                ("press", "PLAY", None),
                ("release", "PLAY"),
                ("turn", 16, 1),
                ("press", "PITCH", None),
                ("release", "PITCH"),
            ],
        )

    def test_boot_cancellation_responsiveness_and_restart(self):
        boot = threading.Event()
        window = self.use_fake(boot=boot)
        window.start("first.zip")
        self.until(lambda: window.view.progress is not None)
        self.assertFalse(window.buttons["PLAY"].isEnabled())
        self.assertTrue(window.isVisible())
        QTest.mouseClick(window.stop_button, Qt.MouseButton.LeftButton)
        self.phase("stopped")
        self.assertIsNone(window.screen.image)
        boot.set()
        window.start("second.syx")
        self.phase("ready")
        self.assertEqual(len(self.sessions), 2)
        self.assertEqual(len({session.owner for session in self.sessions}), 1)
        self.assertNotEqual(self.sessions[0].owner, threading.get_ident())

    def test_saturation_preserves_release_and_skips_rejected_press(self):
        self.flow = threading.Event()
        window = self.use_fake(flow=self.flow, reject="T1")
        window.start("stock.zip")
        self.phase("ready")
        QTest.keyPress(window, Qt.Key.Key_Shift)
        for _ in range(45):
            window.controller.turn(1, 1)
        QTest.keyRelease(window, Qt.Key.Key_Shift)
        self.assertGreater(window.controller.view.busy, 0)
        self.flow.set()
        guest = self.sessions[0]
        self.until(lambda: ("release", "FUNCTION") in guest.calls)
        self.assertLessEqual(guest.calls.count(("turn", 1, 1)), 30)
        QTest.mouseClick(window.buttons["T1"], Qt.MouseButton.LeftButton)
        QTest.mouseClick(window.buttons["T2"], Qt.MouseButton.LeftButton)
        self.until(lambda: ("release", "T2") in guest.calls)
        self.assertNotIn(("release", "T1"), guest.calls)

    def test_teardown_failure_clears_guest_state(self):
        window = self.use_fake(integrity=False)
        window.start("stock.zip")
        self.phase("ready")
        QTest.mouseClick(window.stop_button, Qt.MouseButton.LeftButton)
        self.phase("failed")
        self.assertEqual(window.view.error, "integrity")
        self.assertIsNone(window.screen.image)
        self.assertFalse(window.buttons["T1"].lit)
        self.assertTrue(window.open_button.isEnabled())

    def test_close_during_initial_start(self):
        window = self.use_fake(boot=threading.Event())
        window.start("stock.zip")
        self.close_window()
        self.assertEqual(window.controller.view.phase, "stopped")


@unittest.skipUnless(os.environ.get("CYCLES_STOCK"), "set CYCLES_STOCK for isolated stock desktop")
class DesktopStock(DesktopCase):
    def test_isolated_stock_desktop(self):
        hits = []

        class ObserveHits(EmulatorSession):
            def press(self, control, *, velocity=None):
                reply = super().press(control, velocity=velocity)
                if velocity is not None:
                    hits.append((control, velocity))
                return reply

        window = self.use_window(ObserveHits)
        window.start(os.environ["CYCLES_STOCK"])
        self.phase("ready", seconds=1850)
        shown = window.view.lcd
        self.assertIsNotNone(window.screen.image)
        QTest.mouseClick(window.buttons["MACHINE"], Qt.MouseButton.LeftButton)
        self.until(
            lambda: window.view.lcd is not None and window.view.lcd.data != shown.data, seconds=90
        )
        QTest.mouseClick(window.buttons["BACK"], Qt.MouseButton.LeftButton)
        for velocity in (24, 117):
            window.velocity.setValue(velocity)
            QTest.mouseClick(window.buttons["T1"], Qt.MouseButton.LeftButton)
        self.until(lambda: hits == [("T1", 24), ("T1", 117)], seconds=90)

        QTest.keyClick(window, Qt.Key.Key_Return)
        self.until(lambda: window.buttons["PLAY"].lit, seconds=90)
        masks = set()

        def advancing():
            masks.add(tuple(label for label in window.profile.trigs if window.buttons[label].lit))
            return len(masks - {()}) >= 3

        self.until(advancing, seconds=120)
        QTest.mouseClick(window.buttons["STOP"], Qt.MouseButton.LeftButton)
        self.until(
            lambda: window.buttons["STOP"].lit and not window.buttons["PLAY"].lit, seconds=90
        )
        QTest.mouseClick(window.stop_button, Qt.MouseButton.LeftButton)
        self.phase("stopped", seconds=85)
        report = window.view.report
        self.assertTrue(report.graceful and report.workspace_removed)
        self.assertTrue(report.source_unchanged and report.copy_unchanged)
        self.assertIsNone(window.screen.image)


@unittest.skipUnless(os.environ.get("CYCLES_STOCK"), "set CYCLES_STOCK for isolated stock audio")
@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "needs FFmpeg and ffprobe")
class DesktopAudioStock(DesktopCase):
    def test_stock_audio_lab_capture_and_export(self):
        window = self.use_window(EmulatorSession)
        window.start(os.environ["CYCLES_STOCK"])
        self.phase("ready", seconds=1850)
        left = Qt.MouseButton.LeftButton
        QTest.mouseClick(window.audio_button, left)
        lab = window.audio_lab
        QTest.mouseClick(lab.enable, left)
        self.until(lambda: lab.engine.view.enabled, seconds=10)
        lab.title.setText("Stock desktop exercise")
        with tempfile.TemporaryDirectory(prefix="cycles-desktop-audio-", dir="/tmp") as folder:
            target = Path(folder) / "take.wav"
            self.assertTrue(lab.begin_capture(target))
            self.until(lambda: lab.engine.view.recording, seconds=10)
            QTest.mouseClick(window.buttons["T1"], left)
            self.until(lambda: any(lab.engine.view.peaks), seconds=30)
            QTest.mouseClick(window.buttons["PLAY"], left)
            self.until(lambda: window.buttons["PLAY"].lit, seconds=30)
            self.until(lambda: lab.engine.view.capture_frames >= 24000, seconds=60)
            QTest.mouseClick(window.buttons["STOP"], left)
            self.until(lambda: not window.buttons["PLAY"].lit, seconds=30)
            self.assertTrue(lab.engine.request("end_record"))
            self.until(lambda: lab.engine.view.capture_name == target.name, seconds=10)
            for codec in ("wav", "mp3", "flac"):
                path = target.with_suffix(f".{codec}")
                if codec != "wav":
                    self.assertTrue(lab.begin_export(path, codec))
                    self.until(
                        lambda name=path.name: lab.engine.view.export_name == name, seconds=60
                    )
                probe = json.loads(
                    subprocess.check_output(
                        [
                            "ffprobe",
                            "-v",
                            "error",
                            "-show_streams",
                            "-show_format",
                            "-of",
                            "json",
                            path,
                        ]
                    )
                )
                stream = probe["streams"][0]
                self.assertEqual(stream["codec_name"], "pcm_s16le" if codec == "wav" else codec)
                self.assertEqual((int(stream["sample_rate"]), stream["channels"]), (48000, 2))
                self.assertGreaterEqual(float(probe["format"]["duration"]), 0.5)
                self.assertEqual(probe["format"]["tags"]["title"], "Stock desktop exercise")
            window.stop()
            self.phase("stopped", seconds=85)
            self.assertTrue(window.view.report.graceful and window.view.report.workspace_removed)
            self.assertTrue(
                window.view.report.source_unchanged and window.view.report.copy_unchanged
            )


@unittest.skipUnless(
    os.environ.get("CYCLES_STOCK") and os.environ.get("CYCLES_PACED_AUDIO") == "1",
    "set CYCLES_STOCK and CYCLES_PACED_AUDIO=1 for the paced stock measurement",
)
class DesktopPacedStock(DesktopCase):
    def test_interactive_virtual_monitor(self):
        execution = os.environ.get("CYCLES_PACED_EXECUTION", "bounded-idle")
        window = self.use_window(lambda path: EmulatorSession(path, execution=execution))
        window.start(os.environ["CYCLES_STOCK"])
        self.phase("ready", seconds=1850)
        left = Qt.MouseButton.LeftButton
        QTest.mouseClick(window.audio_button, left)
        lab = window.audio_lab
        QTest.mouseClick(lab.enable, left)
        self.until(lambda: lab.engine.view.enabled, seconds=10)
        QTest.mouseClick(window.buttons["PLAY"], left)
        self.until(lambda: window.buttons["PLAY"].lit, seconds=30)
        QTest.mouseClick(lab.monitor, left)
        self.until(lambda: lab.engine.view.monitor_path is not None, seconds=10)
        path = Path(lab.engine.view.monitor_path)
        received = []
        stop_reader = threading.Event()
        active = threading.Event()
        sampling = threading.Event()

        def read_fifo():
            frames = nonzero_reads = 0
            while not stop_reader.is_set():
                try:
                    data = os.read(fd, 8192)
                except BlockingIOError:
                    data = b""
                if data:
                    active.set()
                    if sampling.is_set():
                        frames += len(data) // 4
                        nonzero_reads += int(any(data))
                else:
                    stop_reader.wait(0.002)
            received.append((frames, nonzero_reads))

        fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
        reader = threading.Thread(target=read_fifo)
        reader.start()
        try:
            self.until(active.is_set, seconds=15)
            before = lab.engine.view
            started = time.monotonic()
            sampling.set()
            interval = QEventLoop()
            timer = QTimer()
            timer.setSingleShot(True)
            timer.setTimerType(Qt.TimerType.PreciseTimer)
            timer.timeout.connect(interval.quit)
            timer.start(10000)
            interval.exec()
            after = lab.engine.view
            elapsed = time.monotonic() - started
            self.assertTrue(window.buttons["PLAY"].lit)
        finally:
            stop_reader.set()
            reader.join()
            os.close(fd)

        frames, nonzero_reads = received[0]
        guest_frames = after.frames - before.frames
        print(
            json.dumps(
                {
                    "execution": execution,
                    "seconds": elapsed,
                    "guest_frames": guest_frames,
                    "guest_speed": guest_frames / 48000 / elapsed,
                    "fifo_frames": frames,
                    "nonzero_fifo_reads": nonzero_reads,
                    "worker_dropped": after.worker_dropped - before.worker_dropped,
                    "host_dropped": after.host_dropped - before.host_dropped,
                    "monitor_dropped": after.monitor_dropped - before.monitor_dropped,
                    "monitor_underruns": after.monitor_underruns - before.monitor_underruns,
                }
            ),
            flush=True,
        )
        self.assertGreater(guest_frames, 0)
        self.assertGreater(frames, 0)
        self.assertGreater(nonzero_reads, 0)
        QTest.mouseClick(window.buttons["STOP"], left)
        self.until(
            lambda: not window.buttons["PLAY"].lit and window.buttons["STOP"].lit, seconds=30
        )
        window.stop()
        self.phase("stopped", seconds=85)
        self.until(lambda: not path.exists())
        report = window.view.report
        self.assertTrue(report.graceful and report.workspace_removed)
        self.assertTrue(report.source_unchanged and report.copy_unchanged)
