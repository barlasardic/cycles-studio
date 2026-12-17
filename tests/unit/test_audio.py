"""Host PCM processing, file boundaries and private virtual output."""

import json
import math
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
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from cycles_studio.adapter import PcmBlock  # noqa: E402
from cycles_studio.audio import (  # noqa: E402
    FFT_SIZE,
    Analyzer,
    AudioEngine,
)
from cycles_studio.audio_files import Export, WavCapture  # noqa: E402
from cycles_studio.audio_pacing import (  # noqa: E402
    MONITOR_FRAMES,
    MONITOR_INTERVAL,
    MONITOR_LIMIT,
    MONITOR_START,
    FifoMonitor,
)


def signal(frames=FFT_SIZE):
    return b"".join(
        struct.pack("<hh", int(12000 * math.sin(math.tau * 32 * i / FFT_SIZE)), 0)
        for i in range(frames)
    )


def wait_for(predicate, seconds=6):
    end = time.monotonic() + seconds
    while not predicate() and time.monotonic() < end:
        time.sleep(0.01)
    if not predicate():
        raise AssertionError("audio condition timed out")


class AudioAnalysis(unittest.TestCase):
    def test_waveform_fft_stereo_and_clipping(self):
        a = Analyzer()
        a.feed(signal())
        self.assertEqual((a.frames, a.clipped), (FFT_SIZE, 0))
        self.assertEqual(a.peaks, (12000 / 32768, 0))
        self.assertAlmostEqual(a.rms[0], 12000 / (32768 * math.sqrt(2)), places=4)
        view = a.fields()
        self.assertEqual(len(view["waveform"]), FFT_SIZE // 8)
        self.assertEqual(max(range(len(view["spectrum"])), key=view["spectrum"].__getitem__), 32)
        a.feed(struct.pack("<hh", -32768, 32767))
        self.assertEqual(a.clipped, 2)

    def test_fifo_real_bytes_underrun_and_cleanup(self):
        monitor = FifoMonitor()
        path = monitor.path
        try:
            self.assertEqual(path.parent.stat().st_mode & 0o777, 0o700)
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            monitor.pump(time.monotonic())
            self.assertTrue(monitor.waiting)
            reader = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
            try:
                monitor.pump(time.monotonic())
                data = signal(MONITOR_START)
                monitor.feed(data)
                interval = MONITOR_FRAMES / 48_000
                received = bytearray()
                for _ in range(MONITOR_START // MONITOR_FRAMES + 1):
                    monitor.pump(monitor.next_tick + interval / 10)
                    received.extend(os.read(reader, 4 * MONITOR_FRAMES))
                self.assertEqual(received, data + bytes(4 * MONITOR_FRAMES))
                self.assertEqual(monitor.underruns, 1)
            finally:
                os.close(reader)
            monitor.pump(monitor.next_tick + interval / 10)
            self.assertTrue(monitor.waiting)
        finally:
            monitor.close()
        self.assertFalse(path.exists())

    def test_fifo_short_lateness_and_backpressure_preserve_pcm(self):
        monitor = FifoMonitor()
        self.addCleanup(monitor.close)
        reader = os.open(monitor.path, os.O_RDONLY | os.O_NONBLOCK)
        self.addCleanup(os.close, reader)
        monitor.pump(time.monotonic())
        packet_bytes = 4 * MONITOR_FRAMES
        data = signal(MONITOR_START)
        monitor.feed(data)
        late = monitor.next_tick + 1.25 * MONITOR_INTERVAL
        with mock.patch("os.write", side_effect=BlockingIOError):
            monitor.pump(late)
        self.assertEqual(monitor.buffer, data)
        self.assertGreater(monitor.wait_time(late), 0)

        monitor.pump(late + 0.003)
        received = os.read(reader, 2 * packet_bytes)
        if len(received) < 2 * packet_bytes:
            # Linux may provide a pipe large enough for only one packet.
            monitor.pump(late + 0.006)
            received += os.read(reader, packet_bytes)
        self.assertEqual(received, data[: 2 * packet_bytes])
        self.assertEqual(monitor.buffer, data[2 * packet_bytes :])
        self.assertEqual((monitor.underruns, monitor.dropped), (0, 0))

    def connected_monitor(self, frames=MONITOR_START):
        monitor = FifoMonitor()
        self.addCleanup(monitor.close)
        reader = os.open(monitor.path, os.O_RDONLY | os.O_NONBLOCK)
        self.addCleanup(os.close, reader)
        monitor.pump(time.monotonic())
        monitor.feed(signal(frames))
        return monitor

    def assertAccounted(self, monitor, frames, dropped, total=MONITOR_START):
        self.assertEqual((monitor.frames, monitor.dropped), (frames, dropped))
        self.assertEqual(monitor.frames + monitor.dropped + len(monitor.buffer) // 4, total)

    def test_second_write_failure_keeps_the_first_packet_counted(self):
        for error, dropped in ((BrokenPipeError, 4 * MONITOR_FRAMES), (BlockingIOError, 0)):
            with self.subTest(error=error.__name__):
                monitor = self.connected_monitor()
                with mock.patch("os.write", side_effect=[4 * MONITOR_FRAMES, error]):
                    monitor.pump(monitor.next_tick + 1.25 * MONITOR_INTERVAL)
                self.assertAccounted(monitor, MONITOR_FRAMES, dropped)
                monitor.close()  # whatever is still queued is discarded once
                self.assertAccounted(monitor, MONITOR_FRAMES, 4 * MONITOR_FRAMES)
                monitor.close()
                self.assertAccounted(monitor, MONITOR_FRAMES, 4 * MONITOR_FRAMES)

    def test_first_write_failure_submits_nothing(self):
        monitor = self.connected_monitor()
        with mock.patch("os.write", side_effect=BrokenPipeError):
            monitor.pump(monitor.next_tick + 1.25 * MONITOR_INTERVAL)
        self.assertTrue(monitor.waiting)
        self.assertAccounted(monitor, 0, MONITOR_START)

    def test_overflow_is_bounded_and_counted(self):
        monitor = self.connected_monitor()
        monitor.feed(signal(MONITOR_LIMIT))
        self.assertEqual(len(monitor.buffer), 4 * MONITOR_LIMIT)
        self.assertAccounted(monitor, 0, MONITOR_START, MONITOR_START + MONITOR_LIMIT)

    def test_inserted_silence_is_not_counted_as_guest_pcm(self):
        extra = 100
        monitor = self.connected_monitor(MONITOR_START + extra)
        with mock.patch("os.write", return_value=4 * MONITOR_FRAMES) as write:
            for _ in range(7):
                monitor.pump(monitor.next_tick + MONITOR_INTERVAL / 10)
        self.assertEqual(write.call_count, 7)
        self.assertAccounted(monitor, MONITOR_START + extra, 0, MONITOR_START + extra)
        self.assertEqual(monitor.underruns, 2)  # one partly and one fully silent packet

    def test_monitor_cleanup_failure_keeps_the_audio_thread(self):
        class FailingMonitor(FifoMonitor):
            def pump(self, now):
                raise OSError("synthetic")

            def close(self):
                super().close()
                raise OSError("synthetic")

        engine = AudioEngine(monitor_factory=FailingMonitor)
        try:
            engine.enable()
            engine.request("monitor", True)
            wait_for(lambda: engine.view.notice == "audio_cleanup_failed")
            self.assertFalse(engine.view.monitoring)
            self.assertFalse(engine.closed)
        finally:
            engine.close()
            wait_for(lambda: engine.closed)

    def test_fifo_long_lateness_counts_unserved_deadlines(self):
        monitor = FifoMonitor()
        self.addCleanup(monitor.close)
        reader = os.open(monitor.path, os.O_RDONLY | os.O_NONBLOCK)
        self.addCleanup(os.close, reader)
        monitor.pump(time.monotonic())
        data = signal(MONITOR_START)
        monitor.feed(data)
        late = monitor.next_tick + 3.25 * MONITOR_INTERVAL
        with mock.patch("os.write", return_value=4 * MONITOR_FRAMES) as write:
            monitor.pump(late)
        self.assertEqual(write.call_count, 2)
        self.assertEqual(monitor.buffer, data[8 * MONITOR_FRAMES :])
        self.assertEqual((monitor.underruns, monitor.dropped), (2, 0))


class AudioFiles(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="cycles-audio-test-", dir="/tmp")
        self.addCleanup(self.temp.cleanup)
        self.folder = Path(self.temp.name)

    def test_wav_exclusive_boundaries_and_modified_source(self):
        path = self.folder / "cap.wav"
        wav = WavCapture(path, "Synthetic")
        wav.write(signal())
        self.assertTrue(wav.finish(True))
        with wave.open(str(path), "rb") as result:
            self.assertEqual(result.getparams()[:4], (2, 2, 48000, FFT_SIZE))
            self.assertEqual(result.readframes(FFT_SIZE), signal())
        with self.assertRaises(FileExistsError):
            WavCapture(path, "")
        other = self.folder / "link.wav"
        other.symlink_to(path)
        with self.assertRaises(FileExistsError):
            WavCapture(other, "")
        with self.assertRaisesRegex(ValueError, "checkout_destination"):
            WavCapture(ROOT / "unused.wav", "")
        with path.open("r+b") as stream:
            stream.seek(55)
            stream.write(b"x")
        with self.assertRaisesRegex(ValueError, "capture_changed"):
            wav.output.open_verified()

    @unittest.skipUnless(
        shutil.which("ffmpeg") and shutil.which("ffprobe"), "needs FFmpeg and ffprobe"
    )
    def test_ffmpeg_mp3_and_flac_with_metadata(self):
        wav = WavCapture(self.folder / "cap.wav", "Original")
        data = signal(24000)
        wav.write(data)
        wav.finish(True)
        for codec, ff_name, bitrate in (("flac", "flac", 192), ("mp3", "mp3", 256)):
            path = self.folder / f"export.{codec}"
            job = Export(wav.output, path, codec, bitrate, "Percussion · α")
            try:
                end = time.monotonic() + 10
                while (outcome := job.poll()) is None and time.monotonic() < end:
                    time.sleep(0.01)
                self.assertEqual(outcome, "complete")
            finally:
                if job.proc.poll() is None:
                    job.cancel()
            probe = json.loads(
                subprocess.check_output(
                    ["ffprobe", "-v", "error", "-show_streams", "-show_format", "-of", "json", path]
                )
            )
            self.assertEqual(probe["streams"][0]["codec_name"], ff_name)
            self.assertEqual(probe["format"]["tags"]["title"], "Percussion · α")
            self.assertAlmostEqual(float(probe["format"]["duration"]), 0.5, delta=0.06)
            if codec == "mp3":
                self.assertEqual(int(probe["streams"][0]["bit_rate"]), 1000 * bitrate)
            else:
                decoded = subprocess.check_output(
                    ["ffmpeg", "-v", "error", "-i", path, "-f", "s16le", "-"]
                )
                self.assertEqual(decoded, data)

    def test_gap_keeps_valid_prefix_without_replacing_export_source(self):
        engine = AudioEngine()
        try:
            engine.enable()
            wait_for(lambda: engine.view.enabled)
            epoch = engine.stream
            old = self.folder / "good.wav"
            new = self.folder / "partial.wav"
            self.assertTrue(engine.request("record", old, "Good"))
            wait_for(lambda: engine.view.recording)
            engine.feed(epoch, PcmBlock(0, 0, signal()))
            self.assertTrue(engine.request("end_record"))
            wait_for(lambda: engine.view.capture_name == old.name)
            self.assertTrue(engine.request("record", new, "Partial"))
            wait_for(lambda: engine.view.recording)
            engine.feed(epoch, PcmBlock(FFT_SIZE, 0, signal()))
            engine.feed(epoch, PcmBlock(3 * FFT_SIZE, FFT_SIZE, signal()))
            wait_for(lambda: not engine.view.recording and engine.view.partial_name == new.name)
            self.assertEqual(engine.view.capture_name, old.name)
            self.assertEqual(engine.view.worker_dropped, FFT_SIZE)
            with wave.open(str(new), "rb") as result:
                self.assertEqual(result.readframes(3 * FFT_SIZE), signal())
        finally:
            engine.close()
            wait_for(lambda: engine.closed)

    def test_queue_is_bounded_during_blocked_capture(self):
        gate = threading.Event()
        entered = threading.Event()

        class SlowCapture(WavCapture):
            def write(self, data):
                entered.set()
                gate.wait(5)
                super().write(data)

        engine = AudioEngine(capture_factory=SlowCapture)
        target = self.folder / "overflow.wav"
        try:
            engine.enable()
            engine.request("record", target, "")
            wait_for(lambda: engine.view.recording)
            for i in range(80):
                engine.feed(engine.stream, PcmBlock(i * FFT_SIZE, 0, signal()))
                if i == 0:
                    self.assertTrue(entered.wait(1))
            engine.request("end_record")
            gate.set()
            wait_for(lambda: engine.view.partial_name == target.name)
            with wave.open(str(target), "rb") as result:
                self.assertLess(result.getnframes(), 80 * FFT_SIZE)
            self.assertIsNone(engine.view.capture_name)
        finally:
            gate.set()
            engine.close()
            wait_for(lambda: engine.closed)
