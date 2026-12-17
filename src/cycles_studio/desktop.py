"""Qt instrument for the isolated stock Model:Cycles session."""

import argparse
import sys
from functools import partial

from PySide6.QtCore import QCoreApplication, QEvent, QRect, QRectF, Qt, QTimer
from PySide6.QtGui import QColor, QImage, QPainter
from PySide6.QtWidgets import (
    QApplication,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QPushButton,
    QSlider,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from .adapter import EmulatorSession
from .audio_lab import AudioLab
from .audio_playback import SpeakerEndpoint
from .debugger import Debugger
from .firmware import READY_TO_BOOT
from .firmware_manager import FirmwareManager
from .panel import PanelController, read_profile
from .panel_face import (
    ENCODER_POSITIONS,
    KEY_POSITIONS,
    Enclosure,
    gradient,
    paint_encoder,
    paint_key,
    rounded,
)
from .storage_explorer import StorageExplorer

KEY = Qt.Key
KEY_SHORTCUTS = {
    "FUNCTION": KEY.Key_Shift,
    "TRACK": KEY.Key_F1,
    "PATTERN": KEY.Key_F2,
    "RETRIG": KEY.Key_F3,
    "MACHINE": KEY.Key_F4,
    "PUNCH": KEY.Key_F5,
    "GATE": KEY.Key_F6,
    "LFO": KEY.Key_F7,
    "BACK": KEY.Key_Escape,
    "SETTINGS": KEY.Key_F8,
    "TEMPO": KEY.Key_F9,
    "PAGE": KEY.Key_F10,
    "PITCH": KEY.Key_F11,
    "RECORD": KEY.Key_F12,
    "PLAY": KEY.Key_Return,
    "STOP": KEY.Key_Backspace,
}
KEY_SHORTCUTS.update(zip(map(str, range(1, 17)), map(ord, "1234567890QWERTY"), strict=True))
KEY_SHORTCUTS.update(zip((f"T{i}" for i in range(1, 7)), map(ord, "ASDFGH"), strict=True))

BOOT_STEPS = {
    "copy": "Preparing isolated copy",
    "extract": "Reading stock package",
    "card": "Preparing virtual storage",
    "ladder": "Starting virtual hardware",
    "intro": "Starting Model:Cycles",
    "settle": "Waiting for the guest display",
}
ERROR_LABELS = {
    "firmware_rejected": "Stock OS 1.13 verification failed",
    "runtime_unavailable": "The isolated runtime is unavailable",
    "boot_failed": "The guest did not reach its main display",
    "guest_halted": "The guest stopped running",
    "deadline_exceeded": "The isolated worker timed out",
    "worker_died": "The isolated worker exited unexpectedly",
    "integrity": "The input integrity check failed",
    "storage": "The virtual +Drive could not be opened or has no disk space for a save. "
    "Check it in the Storage Explorer",
    "cleanup_failed": "The session workspace could not be removed",
}

STYLE = """
QMainWindow, QWidget#chassis { background: #f6f5f1; color: #2c302c; }
QLabel { color: #30332f; }
QLabel#product { font-size: 13px; font-weight: 600; }
QLabel#caption { font-size: 11px; color: #585a54; }
QFrame#divider { background: #d4d3ca; max-height: 1px; }
QPushButton { color: #343933; background: #fffefb; border: 1px solid #c4c5ba;
  border-radius: 7px; padding: 7px 11px; font-weight: 600; }
QPushButton:hover { background: #e8e9e1; }
QPushButton:disabled { color: #6a6d64; background: #eeede8; border-color: #dad9d0; }
QPushButton#open { color: #f9f8f2; background: #374b49; border-color: #374b49; }
QPushButton#open:hover { background: #455d59; }
QPushButton#open:disabled { color: #6a6d64; background: #eeede8; border-color: #dad9d0; }
QPushButton:focus { border: 2px solid #167674; }
QSlider::groove:horizontal { height: 3px; background: #b4b4a8; border-radius: 1px; }
QSlider::handle:horizontal { background: #455a52; width: 11px; margin: -4px 0; border-radius: 5px; }
QSlider:focus { border: 1px solid #167674; }
"""


def tr(text):
    return QCoreApplication.translate("CyclesPanel", text)


class Screen(QWidget):
    def __init__(self):
        super().__init__()
        self.setObjectName("lcd")
        self.setAccessibleName(tr("Guest LCD"))
        self.image = None

    def set_frame(self, frame):
        self.image = None
        if frame is not None:
            image = QImage(frame.data, 128, 64, 16, QImage.Format.Format_Mono).copy()
            image.setColor(0, QColor("#121d1c").rgb())
            image.setColor(1, QColor("#f4f7e5").rgb())
            self.image = image
        self.update()

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        bezel = QRectF(self.rect()).adjusted(0.9, 0.9, -0.9, -1.2)
        rounded(painter, bezel, 6, gradient(bezel, "#171917", "#4a4a43"), "#a9a499")
        inset = bezel.adjusted(2.4, 2.4, -2.4, -2.4)
        rounded(painter, inset, 3, "#121815")
        scale = min(int(inset.width()) // 128, int(inset.height()) // 64)
        if self.image is not None and scale >= 1:
            w, h = scale * 128, scale * 64
            rect = QRect((self.width() - w) // 2, (self.height() - h) // 2, w, h)
            painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, False)
            painter.drawImage(rect, self.image)


class PanelKey(QToolButton):
    def __init__(self, owner, label, kind, led_id):
        super().__init__()
        self.owner, self.control = owner, label
        self.led_id = led_id
        self.lit = False
        self.kind = kind
        self.caption = (
            tr({"SETTINGS": "SETUP", "MACHINE": "MACH"}.get(label, label)) if label else ""
        )
        self.symbol = {"RECORD": "●", "PLAY": "▶", "STOP": "■"}.get(label, "")
        self.setObjectName(kind)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setText(self.caption)
        self.setAccessibleName(tr(label) if label else self.caption)
        if label is not None:
            self.setToolTip(tr("Hold %1 to press").replace("%1", owner.shortcut_name(label)))
        self.clicked.connect(self._activate)

    def _activate(self):
        if self.control is not None:
            source = ("activate", self)
            self.owner.press(source, self.control)
            self.owner.release(source)

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self.setFocus(Qt.FocusReason.MouseFocusReason)
            self.owner.press(("mouse", self), self.control)
            event.accept()

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self.owner.release(("mouse", self))
            event.accept()

    def event(self, event):
        if event.type() == QEvent.Type.UngrabMouse:
            self.owner.release(("mouse", self))
        return super().event(event)

    def set_held(self, held):
        self.setProperty("held", held)
        self.update()

    def set_lit(self, lit):
        if self.lit != lit:
            self.lit = lit
            self.update()

    def paintEvent(self, event):
        paint_key(
            self,
            self.kind,
            self.caption,
            self.symbol,
            self.property("held"),
            self.lit,
            self.led_id is not None,
        )


class Encoder(PanelKey):
    def __init__(self, owner, number, label):
        pitch = label == "PITCH"
        super().__init__(owner, label if pitch else None, "encoder", None)
        self.number = number
        self.caption = tr({"VOLUME": "MAIN VOLUME"}.get(label, label))
        self.variant = {"LEVEL/DATA": "data", "VOLUME": "volume"}.get(label, "standard")
        self.drag_y = None
        self.wheel = 0
        self.setObjectName(f"encoder-{number}")
        self.setAccessibleName(tr("PITCH encoder and push switch") if pitch else self.caption)
        self.setToolTip(
            tr("Click or hold to push (F11 or Space). Turn with the wheel, drag or arrow keys.")
            if pitch
            else tr("Turn with the wheel, vertical drag or arrow keys.")
        )
        self.push_timer = QTimer(self, interval=180, singleShot=True)
        self.push_timer.timeout.connect(self._push)

    def _push(self):
        self.owner.press(("mouse", self), self.control)

    def clear_gesture(self):
        self.push_timer.stop()
        self.drag_y = None
        self.wheel = 0
        self.owner.release(("mouse", self))

    def wheelEvent(self, event):
        if self.isEnabled():
            self.wheel += event.angleDelta().y()
            steps = int(self.wheel / 120)
            self.wheel -= steps * 120
            self.turn(steps)
            event.accept()

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self.setFocus(Qt.FocusReason.MouseFocusReason)
            self.drag_y = event.position().y()
            if self.control is not None:
                self.push_timer.start()
            event.accept()

    def mouseMoveEvent(self, event):
        if self.drag_y is not None:
            origin = event.position().y()
            step_height = 9 * self.height() / 57
            steps = int((self.drag_y - origin) / step_height)
            if steps:
                self.push_timer.stop()
                self.drag_y -= steps * step_height
                self.turn(steps)
            event.accept()

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            if self.push_timer.isActive() and self.rect().contains(event.position().toPoint()):
                self._push()
            self.clear_gesture()
            event.accept()

    def event(self, event):
        if event.type() in (QEvent.Type.UngrabMouse, QEvent.Type.FocusOut):
            self.clear_gesture()
        return super().event(event)

    def keyPressEvent(self, event):
        if event.key() in (KEY.Key_Up, KEY.Key_Right, KEY.Key_Down, KEY.Key_Left):
            self.turn(1 if event.key() in (KEY.Key_Up, KEY.Key_Right) else -1)
            event.accept()
        else:
            super().keyPressEvent(event)

    def turn(self, steps):
        if steps:
            self.owner.controller.turn(self.number, max(-16, min(16, steps)))

    def paintEvent(self, event):
        paint_encoder(self, self.caption, self.variant, self.property("held"))


class Instrument(QMainWindow):
    def __init__(self, profile=None, controller=None, *, interactive=False, speaker=None):
        super().__init__()
        self.profile = profile if profile is not None else read_profile()
        factory = (
            partial(EmulatorSession, execution="bounded-idle") if interactive else EmulatorSession
        )
        self.controller = controller if controller is not None else PanelController(factory)
        self.buttons = {}
        self.encoders = {}
        self.sources = {}
        self.dialog = None
        self.audio_lab = None
        self.speaker_endpoint = speaker
        self.closing = False
        self.firmware_manager = None
        self.storage_explorer = None
        self.debugger = None
        self.managed_storage = None  # device whose persistent +Drive the session uses
        self.view = None
        self.shortcuts = {int(key): label for label, key in KEY_SHORTCUTS.items()}
        title = (
            "Cycles Studio · Experimental interactive mode"
            if interactive
            else "Cycles Studio · Virtual instrument"
        )
        self.setWindowTitle(tr(title))
        self.setStyleSheet(STYLE)
        self._layout()
        self.resize(1090, 765)
        self.refresh()
        QApplication.instance().installEventFilter(self)
        self.timer = QTimer(self, interval=25)
        self.timer.timeout.connect(self.refresh)
        self.timer.start()

    def _layout(self):
        chassis = QWidget(objectName="chassis")
        self.setCentralWidget(chassis)
        main = QVBoxLayout(chassis)
        main.setContentsMargins(20, 11, 20, 11)
        main.setSpacing(8)
        header = QHBoxLayout()
        header.addWidget(QLabel(tr("Virtual instrument"), objectName="product"))
        header.addStretch()
        self.open_button = QPushButton(tr("Open Stock OS…"), objectName="open")
        self.open_button.clicked.connect(self.choose_source)
        header.addWidget(self.open_button)
        self.stop_button = QPushButton(tr("End Session"))
        self.stop_button.clicked.connect(self.stop)
        header.addWidget(self.stop_button)
        self.audio_button = QPushButton(tr("Audio Lab"))
        self.audio_button.clicked.connect(self.open_audio_lab)
        header.addWidget(self.audio_button)
        self.firmware_button = QPushButton(tr("Firmware Manager"))
        self.firmware_button.clicked.connect(self.open_firmware_manager)
        header.addWidget(self.firmware_button)
        self.storage_button = QPushButton(tr("Storage Explorer"))
        self.storage_button.clicked.connect(self.open_storage_explorer)
        header.addWidget(self.storage_button)
        self.debugger_button = QPushButton(tr("Debugger"))
        self.debugger_button.clicked.connect(self.open_debugger)
        header.addWidget(self.debugger_button)
        main.addLayout(header)

        self.enclosure = Enclosure(tr("Cycles Studio"), tr("Model:Cycles"))
        self.screen = self.enclosure.place(Screen(), 127, 111, 120, 69)
        for label in self.profile.keys:
            if label != "PITCH":
                x, y, width = KEY_POSITIONS[label]
                kind = (
                    "transport"
                    if label in {"RECORD", "PLAY", "STOP"}
                    else "mode-key"
                    if width == 49
                    else "key"
                )
                height = 38 if kind == "mode-key" else 43
                self.enclosure.place(self._key(label, kind), x, y + 6, width, height)
        for code, label in self.profile.encoders:
            x, y = ENCODER_POSITIONS[label]
            knob = self.encoders[code] = Encoder(self, code, label)
            if label == "PITCH":
                self.buttons[label] = knob
            self.enclosure.place(knob, x, y + 8, 66 if label != "LEVEL/DATA" else 44, 57)
        for i, label in enumerate(self.profile.pads):
            self.enclosure.place(self._key(label, "pad"), 205 + 58.2 * i, 310, 47, 50)
        for i, label in enumerate(self.profile.trigs):
            self.enclosure.place(self._key(label, "trig"), 41 + 34.9 * i, 362, 29, 38)
        main.addWidget(self.enclosure, 1)

        velocity_row = QHBoxLayout()
        self.status = QLabel()
        self.status.setAccessibleName(tr("Session status"))
        velocity_row.addWidget(self.status)
        velocity_row.addStretch()
        velocity_row.addWidget(QLabel(tr("Pad velocity"), objectName="caption"))
        self.velocity = QSlider(Qt.Orientation.Horizontal)
        self.velocity.setRange(1, 127)
        self.velocity.setValue(100)
        self.velocity.setMaximumWidth(140)
        self.velocity.setAccessibleName(tr("Pad velocity"))
        self.velocity_value = QLabel("100")
        self.velocity_value.setMinimumWidth(29)
        self.velocity.valueChanged.connect(lambda value: self.velocity_value.setText(str(value)))
        velocity_row.addWidget(self.velocity)
        velocity_row.addWidget(self.velocity_value)
        main.addLayout(velocity_row)
        main.addWidget(QFrame(objectName="divider"))
        self.storage_status = QLabel(tr("Disposable virtual storage"), objectName="caption")
        main.addWidget(self.storage_status)

    def _key(self, label, kind):
        led = next((led for led, mapped in self.profile.leds.items() if mapped == label), None)
        button = self.buttons[label] = PanelKey(self, label, kind, led)
        return button

    def shortcut_name(self, label):
        from PySide6.QtGui import QKeySequence

        if label == "FUNCTION":
            return tr("Shift")
        return QKeySequence(KEY_SHORTCUTS[label]).toString(QKeySequence.SequenceFormat.NativeText)

    def open_audio_lab(self):
        if self.audio_lab is None:
            self.audio_lab = AudioLab(self, self.controller, self.speaker_endpoint)
        self.audio_lab.show()
        self.audio_lab.raise_()
        return self.audio_lab

    def open_firmware_manager(self):
        if self.firmware_manager is None:
            self.firmware_manager = FirmwareManager(self)
        self.firmware_manager.show()
        self.firmware_manager.raise_()
        return self.firmware_manager

    def open_storage_explorer(self):
        if self.storage_explorer is None:
            self.storage_explorer = StorageExplorer(self)
            self.storage_explorer.observe(self.controller.view)
        elif not self.storage_explorer.isVisible():
            self.storage_explorer.refresh()  # devices may have changed meanwhile
        self.storage_explorer.show()
        self.storage_explorer.raise_()
        return self.storage_explorer

    def storage_in_use(self, device_id):
        """True while this window's session uses the device's persistent +Drive."""
        return self.managed_storage == device_id and self.controller.view.phase not in READY_TO_BOOT

    def open_debugger(self):
        """The debugger boots its own disposable session, never this one."""
        if self.debugger is None:
            self.debugger = Debugger(self)
        self.debugger.show()
        self.debugger.raise_()
        return self.debugger

    def can_start_managed(self):
        return (
            not self.closing and self.dialog is None and self.controller.view.phase in READY_TO_BOOT
        )

    def start_managed(self, launch, storage):
        explorer = self.storage_explorer
        if storage is not None and explorer is not None and explorer.changing(storage.device_id):
            return False
        if not self.can_start_managed() or not self.controller.start(
            launch.path, expected_sha256=launch.sha256, storage=storage
        ):
            return False
        self.managed_storage = None if storage is None else storage.device_id
        return True

    def start(self, path):
        if self.controller.start(path):
            self.refresh()

    def choose_source(self):
        if self.dialog is not None:
            return
        dialog = self.dialog = QFileDialog(self, tr("Open Stock OS 1.13"))
        dialog.setFileMode(QFileDialog.FileMode.ExistingFile)
        dialog.setNameFilter(tr("Stock OS packages (*.zip *.ZIP *.syx *.SYX)"))
        dialog.setSupportedSchemes(["file"])
        dialog.fileSelected.connect(self.start)
        dialog.finished.connect(self._close_dialog)
        dialog.open()

    def _close_dialog(self, result):
        self.dialog.deleteLater()
        self.dialog = None

    def stop(self):
        self.controller.stop()
        self.release_all()
        self.refresh()

    def press(self, source, label):
        if source in self.sources:
            return
        if label not in self.sources.values():
            velocity = self.velocity.value() if label in self.profile.pads else None
            if not self.controller.press(label, velocity):
                return
            self.buttons[label].set_held(True)
        self.sources[source] = label

    def release(self, source):
        label = self.sources.pop(source, None)
        if label is not None and label not in self.sources.values():
            self.controller.release(label)
            self.buttons[label].set_held(False)

    def release_all(self):
        for source in tuple(self.sources):
            self.release(source)
        for encoder in self.encoders.values():
            encoder.clear_gesture()

    def eventFilter(self, watched, event):
        kind = event.type()
        if kind == QEvent.Type.ApplicationDeactivate or (
            watched is self and kind == QEvent.Type.WindowDeactivate
        ):
            self.release_all()
        if kind == QEvent.Type.FocusOut and isinstance(watched, PanelKey):
            self.release(("focus", watched))
        if kind not in (QEvent.Type.KeyPress, QEvent.Type.KeyRelease):
            return False
        if not isinstance(watched, QWidget) or watched.window() is not self:
            return False

        key = event.key()
        if key == KEY.Key_Space and isinstance(watched, PanelKey) and watched.control is not None:
            label, source = watched.control, ("focus", watched)
        else:
            label, source = self.shortcuts.get(key), ("key", key)
        if source in self.sources and kind == QEvent.Type.KeyRelease:
            if not event.isAutoRepeat():
                self.release(source)
            return True
        if label is None or self.view.phase != "ready":
            return False
        if event.modifiers() & (
            Qt.KeyboardModifier.ControlModifier
            | Qt.KeyboardModifier.AltModifier
            | Qt.KeyboardModifier.MetaModifier
        ):
            return False
        if kind == QEvent.Type.KeyPress and not event.isAutoRepeat():
            self.press(source, label)
        return True

    def refresh(self):
        view, previous = self.controller.view, self.view
        self.view = view
        if self.firmware_manager is not None:
            self.firmware_manager.observe(view)
        if self.storage_explorer is not None:
            self.storage_explorer.observe(view)
        if self.closing and self.controller.closed:
            self.close()
            return
        if view == previous:
            return
        ready = view.phase == "ready"
        if previous is None or (previous.phase == "ready") != ready:
            if not ready:
                self.release_all()
            for widget in (*self.buttons.values(), *self.encoders.values(), self.velocity):
                widget.setEnabled(ready)
        if previous is None or view.lcd is not previous.lcd:
            self.screen.set_frame(view.lcd)
        if previous is None or view.leds != previous.leds:
            for button in self.buttons.values():
                button.set_lit(button.led_id in view.leds)
        self.open_button.setEnabled(view.phase in READY_TO_BOOT and not self.closing)
        self.stop_button.setEnabled(view.phase in {"starting", "ready"} and not self.closing)
        if view.phase in READY_TO_BOOT:
            self.managed_storage = None
        self.storage_status.setText(
            tr("Persistent virtual +Drive")
            if self.managed_storage is not None
            else tr("Disposable virtual storage")
        )
        self.status.setText(self._status(view))

    def _status(self, view):
        text = self._phase_text(view)
        report = view.report
        if report is None or not report.started or report.storage_committed is None:
            return text
        if report.storage_committed:
            return tr("%1 · virtual +Drive saved").replace("%1", text)
        if view.error == "storage":
            return tr("Saving the virtual +Drive could not be confirmed. Earlier saves are kept")
        return tr("%1 · virtual +Drive keeps its last saved state").replace("%1", text)

    def _phase_text(self, view):
        if view.phase == "starting" and view.progress is not None:
            step = tr(BOOT_STEPS[view.progress.step])
            if view.progress.step == "card":
                step = (
                    tr("Preparing a copy of the persistent +Drive")
                    if self.managed_storage is not None
                    else tr("Preparing disposable storage")
                )
            return (
                tr("%1 · %2%")
                .replace("%1", step)
                .replace("%2", str(round(view.progress.overall * 100)))
            )
        if view.phase == "failed":
            return tr(ERROR_LABELS.get(view.error, "The isolated session failed"))
        if view.phase == "ready" and view.busy:
            return tr("Running · %1 inputs skipped under load").replace("%1", str(view.busy))
        return tr(
            {
                "idle": "Select stock OS 1.13 to begin",
                "starting": "Verifying stock OS 1.13",
                "ready": "Isolated session running",
                "stopping": "Ending isolated session",
                "stopped": "Session ended",
            }[view.phase]
        )

    def closeEvent(self, event):
        if not self.closing:
            self.closing = True
            self.release_all()
            self.controller.close()
            self.open_button.setEnabled(False)
            self.stop_button.setEnabled(False)
            self.audio_button.setEnabled(False)
            self.firmware_button.setEnabled(False)
            self.storage_button.setEnabled(False)
            self.debugger_button.setEnabled(False)
            if self.debugger is not None:
                self.debugger.close()
            if self.storage_explorer is not None:
                self.storage_explorer.shutdown()
            if self.firmware_manager is not None:
                self.firmware_manager.shutdown()
            if self.audio_lab is not None:
                self.audio_lab.close()
        manager = self.firmware_manager
        closed = self.controller.closed
        if closed and manager is not None:
            manager.observe(self.controller.view)
            closed = manager.finish_shutdown()
        if closed and self.storage_explorer is not None:
            closed = self.storage_explorer.finish_shutdown()
        if closed and self.debugger is not None:
            closed = self.debugger.session is None
        if closed:
            self.timer.stop()
            QApplication.instance().removeEventFilter(self)
            event.accept()
        else:
            event.ignore()


def main(argv=None):
    argv = sys.argv if argv is None else argv
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--interactive", action="store_true", help="opt in to experimental interactive emulation"
    )
    parser.add_argument(
        "--speaker",
        metavar="PCI/CARD_INDEX/CARD_ID/PCM",
        help="prefill a PCI analog HDA endpoint for explicit speaker playback",
    )
    options, qt_args = parser.parse_known_args(argv[1:])
    try:
        speaker = SpeakerEndpoint.parse(options.speaker) if options.speaker is not None else None
    except ValueError:
        parser.error("--speaker requires PCI/CARD_INDEX/CARD_ID/PCM")
    app = QApplication([argv[0], *qt_args])
    app.setApplicationName(tr("Cycles Studio"))
    try:
        profile = read_profile()
    except (OSError, ValueError, KeyError):
        sys.stderr.write(
            "The pinned Model:Cycles panel profile is unavailable. Run scripts/setup.py.\n"
        )
        return 1
    window = Instrument(profile, interactive=options.interactive, speaker=speaker)
    window.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
