"""Modeless Audio Lab. The Qt thread displays snapshots and submits requests."""

import math
from pathlib import Path

from PySide6.QtCore import QCoreApplication, QPointF, QRectF, QStandardPaths, Qt, QTimer
from PySide6.QtGui import QColor, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from .audio_files import BITRATES
from .audio_playback import SpeakerEndpoint
from .protocol import PCM_RATE

NOTICES = {
    "output_exists": "Choose a new filename. The existing file was left intact.",
    "checkout_destination": "Choose a destination outside the project directory.",
    "invalid_destination": "Choose a local output file with the selected extension.",
    "ffmpeg_missing": "FFmpeg is unavailable.",
    "capture_changed": "The saved capture changed on disk. Export was stopped.",
    "output_replaced": "The output changed on disk while it was being written.",
    "capture_gap": "The stream lost audio. Capture stopped at the last continuous frame.",
    "wave_limit": "The WAV size limit was reached. The valid prefix was retained.",
    "capture_saved": "WAV capture saved.",
    "capture_incomplete": "Incomplete WAV prefix retained.",
    "capture_discarded": "No complete frames were captured.",
    "export_complete": "Export completed.",
    "export_failed": "FFmpeg could not finish the export.",
    "export_cancelled": "Export cancelled.",
    "export_timeout": "FFmpeg reached its export time limit.",
    "monitor_failed": "The virtual monitor endpoint closed unexpectedly.",
    "audio_cleanup_failed": "Audio cleanup did not complete.",
    "speaker_endpoint": "The selected PCI analog audio endpoint could not be verified.",
    "speaker_missing": "Speaker output requires ALSA aplay.",
    "speaker_busy": "The speaker endpoint is busy. Close the other audio stream and retry.",
    "speaker_stalled": "The speaker player stopped accepting audio.",
    "speaker_failed": "The speaker player exited. Check endpoint access and format support.",
    "audio_io": "The audio operation could not complete.",
}


def tr(text):
    return QCoreApplication.translate("CyclesAudioLab", text)


def dbfs(value):
    return f"{20 * math.log10(value):.1f}" if value else "−∞"


class Trace(QWidget):
    def __init__(self, title, spectrum=False):
        super().__init__()
        self.setMinimumHeight(95)
        self.setAccessibleName(title)
        self.spectrum = spectrum
        self.values = ()

    def set_values(self, values):
        if values is not self.values:
            self.values = values
            self.update()

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor("#202b29"))
        painter.drawRoundedRect(QRectF(self.rect()), 6, 6)
        area = QRectF(self.rect()).adjusted(9, 8, -9, -8)
        painter.setPen(QPen(QColor("#455652"), 1))
        for fraction in (0, 0.25, 0.5, 0.75, 1):
            y = area.top() + area.height() * fraction
            painter.drawLine(QPointF(area.left(), y), QPointF(area.right(), y))
        painter.setPen(QPen(QColor("#99d4b7"), 1.35))
        path = QPainterPath()
        for index, value in enumerate(self.values):
            x = area.left() + index * area.width() / (len(self.values) - 1)
            ratio = (max(-80, min(0, 20 * math.log10(max(value, 0.0001)))) + 80) / 80
            level = ratio if self.spectrum else (value + 1) / 2
            point = QPointF(x, area.bottom() - level * area.height())
            if index:
                path.lineTo(point)
            else:
                path.moveTo(point)
        painter.drawPath(path)


class AudioLab(QDialog):
    def __init__(self, parent, controller, speaker=None):
        super().__init__(parent)
        self.controller = controller
        self.engine = controller.audio
        self.setWindowTitle(tr("Cycles Studio · Audio Lab"))
        self.setModal(False)
        self.resize(615, 565)
        self.picker = None
        self.previous = None
        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 14, 18, 14)

        controls = QHBoxLayout()
        self.enable = QPushButton()
        self.enable.clicked.connect(self._toggle)
        controls.addWidget(self.enable)
        self.monitor = QPushButton()
        self.monitor.clicked.connect(self._toggle_monitor)
        controls.addWidget(self.monitor)
        controls.addStretch()
        layout.addLayout(controls)
        self.endpoint = QLineEdit()
        self.endpoint.setReadOnly(True)
        self.endpoint.setAccessibleName(tr("Virtual monitor FIFO path"))
        layout.addWidget(self.endpoint)

        speaker_controls = QHBoxLayout()
        self.speaker_endpoint = QLineEdit(str(speaker) if speaker is not None else "")
        self.speaker_endpoint.setMaxLength(50)
        self.speaker_endpoint.setPlaceholderText(tr("PCI address / card index / card ID / PCM"))
        self.speaker_endpoint.setAccessibleName(tr("Built-in speaker endpoint"))
        self.speaker_endpoint.textChanged.connect(self._speaker_endpoint_changed)
        speaker_controls.addWidget(self.speaker_endpoint, 1)
        # Two buttons with fixed meanings. A late or repeated click on Stop
        # can never become a start, whatever the player did meanwhile.
        self.start_speaker = QPushButton(tr("Start Speakers"))
        self.start_speaker.clicked.connect(self._start_speaker)
        speaker_controls.addWidget(self.start_speaker)
        self.stop_speaker = QPushButton(tr("Stop Speakers"))
        self.stop_speaker.clicked.connect(self._stop_speaker)
        speaker_controls.addWidget(self.stop_speaker)
        layout.addLayout(speaker_controls)
        self.speaker_status = QLabel()
        self.speaker_status.setWordWrap(True)
        self.speaker_status.setTextFormat(Qt.TextFormat.PlainText)
        layout.addWidget(self.speaker_status)
        self.speaker_input_error = False

        layout.addWidget(QLabel(tr("Waveform · mono preview")))
        self.waveform = Trace(tr("Live waveform"))
        layout.addWidget(self.waveform, 1)
        layout.addWidget(QLabel(tr("Spectrum · 0–24 kHz · 80 dB range")))
        self.spectrum = Trace(tr("Live spectrum"), spectrum=True)
        layout.addWidget(self.spectrum, 1)
        self.levels = QLabel()
        self.counts = QLabel()
        layout.addWidget(self.levels)
        layout.addWidget(self.counts)

        form = QFormLayout()
        self.title = QLineEdit()
        self.title.setMaxLength(120)
        form.addRow(tr("Recording title"), self.title)
        self.bitrate = QComboBox()
        for value in BITRATES:
            self.bitrate.addItem(tr("%1 kb/s").replace("%1", str(value)), value)
        self.bitrate.setCurrentIndex(BITRATES.index(192))
        form.addRow(tr("MP3 bitrate"), self.bitrate)
        layout.addLayout(form)

        buttons = QHBoxLayout()
        self.record = QPushButton(tr("Capture WAV…"))
        self.record.clicked.connect(self.choose_recording)
        buttons.addWidget(self.record)
        self.end_record = QPushButton(tr("Finish WAV"))
        self.end_record.clicked.connect(lambda: self.engine.request("end_record"))
        buttons.addWidget(self.end_record)
        self.mp3 = QPushButton(tr("Export MP3…"))
        self.mp3.clicked.connect(lambda: self.choose_export("mp3"))
        buttons.addWidget(self.mp3)
        self.flac = QPushButton(tr("Export FLAC…"))
        self.flac.clicked.connect(lambda: self.choose_export("flac"))
        buttons.addWidget(self.flac)
        self.cancel = QPushButton(tr("Cancel Export"))
        self.cancel.clicked.connect(lambda: self.engine.request("cancel_export"))
        buttons.addWidget(self.cancel)
        layout.addLayout(buttons)

        self.capture_source = QLabel()
        self.capture_source.setWordWrap(True)
        self.notice = QLabel()
        self.notice.setWordWrap(True)
        self.status = QLabel()
        self.status.setWordWrap(True)
        for label in (self.capture_source, self.notice, self.status):
            label.setTextFormat(Qt.TextFormat.PlainText)
            layout.addWidget(label)
        for button in self.findChildren(QPushButton):
            button.setAutoDefault(False)
            button.setDefault(False)
        self.timer = QTimer(self, interval=100)
        self.timer.timeout.connect(self.refresh)
        self.refresh()

    def showEvent(self, event):
        super().showEvent(event)
        self.refresh()
        self.timer.start()

    def hideEvent(self, event):
        self.timer.stop()
        self.engine.disable()
        super().hideEvent(event)

    def _toggle(self):
        if self.engine.stream is not None:
            self.engine.disable()
        elif self.controller.view.phase == "ready":
            self.engine.enable()

    def _toggle_monitor(self):
        self.engine.request("monitor", not self.engine.view.monitoring)

    def _speaker_endpoint_changed(self):
        self.speaker_input_error = False
        self.refresh(force=True)

    def _stop_speaker(self):
        self.engine.request("speaker", None)
        self.refresh(force=True)

    def _start_speaker(self):
        try:
            endpoint = SpeakerEndpoint.parse(self.speaker_endpoint.text().strip())
        except ValueError:
            self.speaker_input_error = True
            self.refresh(force=True)
            return
        self.speaker_input_error = False
        self.engine.request("speaker", endpoint)
        self.refresh(force=True)

    def begin_capture(self, destination):
        return self.engine.request("record", destination, self.title.text())

    def begin_export(self, destination, codec):
        return self.engine.request("export", destination, codec, self.bitrate.currentData(), "")

    def choose_recording(self):
        self._choose("wav", self.begin_capture)

    def choose_export(self, codec):
        self._choose(codec, lambda path: self.begin_export(path, codec))

    def _choose(self, suffix, action):
        if self.picker is not None:
            return
        music = Path(QStandardPaths.writableLocation(QStandardPaths.StandardLocation.MusicLocation))
        dialog = self.picker = QFileDialog(self, tr("Choose a new audio file"))
        dialog.setAcceptMode(QFileDialog.AcceptMode.AcceptSave)
        dialog.setFileMode(QFileDialog.FileMode.AnyFile)
        dialog.setOption(QFileDialog.Option.DontConfirmOverwrite)
        dialog.setSupportedSchemes(["file"])
        dialog.setDirectory(str(music if music.is_dir() else Path.home()))
        dialog.setNameFilter(f"{suffix.upper()} (*.{suffix})")
        dialog.setDefaultSuffix(suffix)
        dialog.fileSelected.connect(action)
        dialog.finished.connect(self._picker_finished)
        dialog.open()

    def _picker_finished(self):
        self.picker.deleteLater()
        self.picker = None

    def refresh(self, *, force=False):
        v = self.engine.view
        ready = self.controller.view.phase == "ready"
        current = (ready, v)
        if current == self.previous and not force:
            return
        self.previous = current
        enabled = ready and v.enabled
        self.enable.setEnabled(ready)
        self.enable.setText(tr("Disable Audio") if v.enabled else tr("Enable Audio"))
        self.monitor.setText(
            tr("Close Virtual Monitor") if v.monitoring else tr("Open Virtual Monitor")
        )
        self.monitor.setEnabled(enabled)
        self.endpoint.setVisible(v.monitor_path is not None)
        if self.endpoint.text() != (v.monitor_path or ""):
            self.endpoint.setText(v.monitor_path or "")
        speaker_off = v.speaker_state == "off"
        self.speaker_endpoint.setEnabled(enabled and speaker_off)
        self.start_speaker.setEnabled(
            enabled and speaker_off and bool(self.speaker_endpoint.text().strip())
        )
        self.stop_speaker.setEnabled(not speaker_off and v.speaker_state != "stopping")
        speaker_status = {
            "off": "Speaker output off",
            "starting": "Opening selected speaker endpoint…",
            "buffering": "Speaker endpoint open · buffering audio",
            "playing": "Speaker output active",
            "stopping": "Stopping speaker output…",
        }
        message = tr(speaker_status[v.speaker_state])
        if self.speaker_input_error:
            message = tr("Enter a speaker endpoint as PCI address/card index/card ID/PCM.")
        elif v.speaker_error:
            message = tr(NOTICES.get(v.speaker_error, "Could not open or continue speaker output."))
        if not self.speaker_input_error and (v.speaker_state == "playing" or v.speaker_error):
            counters = tr(
                "%1 frames submitted · %2 pacing gaps · %3 ALSA underruns · %4 frames dropped"
            )
            for mark, value in (
                ("%1", v.speaker_frames),
                ("%2", v.speaker_underruns),
                ("%3", v.speaker_xruns),
                ("%4", v.speaker_dropped),
            ):
                counters = counters.replace(mark, str(value))
            message += " · " + counters
        self.speaker_status.setText(message)
        self.record.setEnabled(enabled and not v.recording)
        self.end_record.setEnabled(v.recording)
        self.mp3.setEnabled(v.capture_name is not None and not v.exporting)
        self.flac.setEnabled(self.mp3.isEnabled())
        self.cancel.setEnabled(v.exporting)
        self.waveform.set_values(v.waveform if enabled else ())
        self.spectrum.set_values(v.spectrum if enabled else ())
        self.levels.setText(
            tr("Peak L %1 / R %2 dBFS   ·   RMS L %3 / R %4 dBFS")
            .replace("%1", dbfs(v.peaks[0]))
            .replace("%2", dbfs(v.peaks[1]))
            .replace("%3", dbfs(v.rms[0]))
            .replace("%4", dbfs(v.rms[1]))
        )
        self.counts.setText(
            tr("%1 s analyzed   ·   %2 clipped samples   ·   %3 guest / %4 host frames dropped")
            .replace("%1", f"{v.frames / PCM_RATE:.2f}")
            .replace("%2", str(v.clipped))
            .replace("%3", str(v.worker_dropped))
            .replace("%4", str(v.host_dropped))
        )
        source = (
            tr("Export source · %1 (%2 s)")
            .replace("%1", v.capture_name)
            .replace("%2", f"{v.saved_frames / PCM_RATE:.2f}")
            if v.capture_name
            else ""
        )
        if v.recording:
            source += "\n" + tr("Capturing WAV · %1 s").replace(
                "%1", f"{v.capture_frames / PCM_RATE:.2f}"
            )
        self.capture_source.setText(source.strip())
        state = [tr(NOTICES.get(v.notice, "Audio operation unavailable"))] if v.notice else []
        if v.partial_name:
            state.append(tr("Incomplete file · %1").replace("%1", v.partial_name))
        if v.exporting:
            state.append(tr("Encoding export…"))
        if v.export_name:
            state.append(tr("Export · %1").replace("%1", v.export_name))
        self.notice.setText("\n".join(state))
        if v.monitoring:
            note = (
                tr("Waiting for a FIFO reader")
                if v.monitor_waiting
                else tr("Virtual monitor connected")
            )
            self.status.setText(
                tr("%1 · %2 underruns · %3 frames dropped")
                .replace("%1", note)
                .replace("%2", str(v.monitor_underruns))
                .replace("%3", str(v.monitor_dropped))
            )
        else:
            self.status.setText(tr("48 kHz stereo"))
