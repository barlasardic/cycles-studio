"""Read-only CPU and memory viewer with its own private baseline stock session.

The session belongs to one thread per start. It sends immutable readings, each
together with the thread that took it, so a window never shows a result of an
earlier session. Guest values exist only in the open window. They are never
copied to the clipboard, logged or saved.
"""

import argparse
import math
import sys
from dataclasses import dataclass
from pathlib import Path
from queue import Empty, SimpleQueue
from threading import Event
from time import monotonic, sleep

from PySide6.QtCore import QRegularExpression, Qt, QThread, Signal
from PySide6.QtGui import QFontDatabase, QRegularExpressionValidator
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QFileDialog,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QSpinBox,
    QVBoxLayout,
)

from . import errors
from .adapter import Deadlines, EmulatorSession, State
from .protocol import DEBUG_DDR_END, DEBUG_DDR_START, MAX_ADVANCE_MS, MAX_DEBUG_BYTES

SLICE_MS = 20  # how soon Pause and End Session take effect, in emulated time
SAMPLE_S = 0.25  # time between readings while the guest runs
CHECK_S = 0.25  # time between looks at the worker process while the guest rests
STACK_BYTES = 64
DEADLINES = Deadlines(command=30.0)  # no request here runs longer than one slice
BOUNDARY = (
    "Read-only. The guest pauses at the timing boundary after a run. Advance moves emulated "
    "time, not single instructions. Single steps and breakpoints are unavailable. The pinned "
    "engine's run loop has no verified way to pause at an instruction."
)
STYLE = """
QDialog#debugger { background: #f6f5f1; color: #2c302c; }
QGroupBox { color: #30332f; font-weight: 600; border: 1px solid #d4d3ca; border-radius: 7px;
  margin-top: 9px; padding-top: 9px; }
QGroupBox::title { subcontrol-origin: margin; left: 10px; padding: 0 4px; }
QLabel[changed="true"] { background: #ffe3b0; font-weight: 700; border-radius: 3px; }
QLineEdit { color: #30332f; background: #fffefb; border: 1px solid #c4c5ba;
  border-radius: 5px; padding: 4px; }
"""


@dataclass(frozen=True)
class Reading:
    """One look at the CPU between two worker commands."""

    ms: float
    registers: dict
    running: bool = False
    halted: bool = False
    stack: bytes | None = None
    memory: tuple[int, bytes | None] | None = None  # None: the page is not mapped


class DebugSession(QThread):
    """Owns one opted-in session from boot to cleanup."""

    sent = Signal(object, object)  # this thread, then a step name, a Reading or None

    def __init__(self, firmware, factory=EmulatorSession, parent=None):
        super().__init__(parent)
        self.firmware = firmware
        self.factory = factory
        self.commands = SimpleQueue()
        self.cancelled = Event()
        self.paused = Event()
        self.failure = None  # an error code, once the thread has finished
        self.ms = 0.0
        self.halted = False
        self.watch = None

    # -- called by the window -------------------------------------------------
    def advance(self, ms=None):
        """Run for ``ms`` emulated milliseconds, or until ``pause``."""
        self.paused.clear()
        self.commands.put(("advance", ms))

    def pause(self):
        self.paused.set()

    def read_memory(self, address, size):
        self.commands.put(("memory", (address, size)))

    def shutdown(self):
        self.cancelled.set()
        self.commands.put(None)

    # -- this thread ----------------------------------------------------------
    def run(self):
        session = None
        try:
            session = self.factory(self.firmware, debug=True, deadlines=DEADLINES)
            ready = session.start(
                progress=lambda info: self.sent.emit(self, info.step),
                cancel=self.cancelled.is_set,
            )
            self.ms = ready.emulated_ms
            self._read(session)
            while (command := self._next(session)) is not None and not self.cancelled.is_set():
                action, value = command
                if action == "advance":
                    self._advance(session, value)
                else:
                    self.watch = value
                self._read(session)
        except errors.Cancelled:
            pass  # only shutdown() cancels
        except errors.StudioError as exc:
            self.failure = exc.code
        except Exception:
            self.failure = errors.StudioError.code  # no details: they could hold guest values
        finally:
            self._close(session)

    def _next(self, session):
        """Wait for a command. The guest rests, but its worker can still die."""
        while True:
            try:
                return self.commands.get(timeout=CHECK_S)
            except Empty:
                session.check_worker()  # raises WorkerDied after cleaning up

    def _close(self, session):
        if session is None:
            return
        try:
            report = session.stop()
            if session.state is State.FAILED and session.error is not None:
                self.failure = self.failure or session.error.code
            if report.source_unchanged is False or report.copy_unchanged is False:
                self.failure = self.failure or errors.IntegrityError.code
            if not report.workspace_removed:
                self.failure = self.failure or "cleanup_failed"
        except Exception:
            self.failure = self.failure or "cleanup_failed"

    def _advance(self, session, ms):
        target = math.inf if ms is None else self.ms + ms
        due = monotonic()
        sample = due + SAMPLE_S
        while not (self.halted or self.paused.is_set() or self.cancelled.is_set()):
            left = target - self.ms
            if left <= 0:
                break
            result = session.advance(SLICE_MS if left > SLICE_MS else math.ceil(left))
            # Never run ahead of real time, and do not catch up after a slow slice.
            now = monotonic()
            due = max(due + (result.emulated_ms - self.ms) / 1000, now)
            self.ms, self.halted = result.emulated_ms, result.halted
            if now >= sample:
                self.sent.emit(self, Reading(self.ms, session.debug_registers(), running=True))
                sample = now + SAMPLE_S
            sleep(min(due - now, SLICE_MS / 1000))

    def _read(self, session):
        if self.cancelled.is_set():
            return
        registers = session.debug_registers()
        top = registers["a7"]
        stack = self._bytes(session, top, min(STACK_BYTES, DEBUG_DDR_END - top))
        memory = None
        if self.watch is not None:
            memory = self.watch[0], self._bytes(session, *self.watch)
        self.sent.emit(
            self, Reading(self.ms, registers, False, self.halted, stack=stack, memory=memory)
        )

    @staticmethod
    def _bytes(session, address, size):
        """-> the bytes, or None if the range is outside mapped canonical DDR."""
        if not DEBUG_DDR_START <= address < DEBUG_DDR_END:
            return None
        try:
            return session.debug_memory(address, size)
        except errors.InvalidArgument:
            return None


def status_text(sr):
    """Decode the ColdFire status register."""
    flags = "".join(
        flag if sr >> bit & 1 else "–" for flag, bit in zip("XNZVC", (4, 3, 2, 1, 0), strict=True)
    )
    mode = "Supervisor" if sr & 0x2000 else "User"
    return f"{mode} · interrupt level {sr >> 8 & 7} · flags {flags}"


def dump_text(address, data):
    """Hexadecimal and ASCII rows of 16 bytes."""
    rows = []
    for offset in range(0, len(data), 16):
        row = data[offset : offset + 16]
        text = "".join(chr(byte) if 0x20 <= byte < 0x7F else "." for byte in row)
        rows.append(f"{address + offset:08X}  {row.hex(' ').upper():<47}  {text}")
    return "\n".join(rows)


def stack_text(address, data):
    """Longwords upward from A7. Big-endian, as the guest reads them."""
    return "\n".join(
        f"+{offset:02X}  {address + offset:08X}  {data[offset : offset + 4].hex().upper()}"
        for offset in range(0, len(data), 4)
    )


class Debugger(QDialog):
    def __init__(self, parent=None, firmware=None, factory=EmulatorSession):
        super().__init__(parent, objectName="debugger")
        self.factory = factory
        self.firmware = firmware
        self.session = None
        self.closing = False
        self.dialog = None
        self.phase = "idle"  # idle, starting, running, paused, halted, stopping or ended
        self.last = None  # the previous Reading
        self.stack_address = None
        self.setWindowTitle("Cycles Studio · Virtual Debugger")
        self.setStyleSheet(STYLE)
        self._build()
        self._show_package()
        self._enter("idle", "Choose a stock OS 1.13 package. The session is separate and private.")

    # -- layout ---------------------------------------------------------------
    def _build(self):
        layout = QVBoxLayout(self)
        layout.setSpacing(8)
        top = QHBoxLayout()
        self.package = self._label()
        self.open_button = self._button("Open Stock OS…", self.choose_source)
        self.start_button = self._button("Start Debug Session", self.start)
        self.stop_button = self._button("End Session", self.stop)
        top.addWidget(self.package, 1)
        for button in (self.open_button, self.start_button, self.stop_button):
            top.addWidget(button)
        layout.addLayout(top)
        self.status = self._label()
        self.status.setAccessibleName("Debugger status")
        layout.addWidget(self.status)

        execution = QGroupBox("Execution")
        box = QVBoxLayout(execution)
        row = QHBoxLayout()
        self.run_button = self._button("Run", lambda: self._advance(None))
        self.pause_button = self._button("Pause", self.pause)
        self.ms = QSpinBox(minimum=1, maximum=MAX_ADVANCE_MS, value=10, suffix=" ms")
        self.ms.setAccessibleName("Emulated milliseconds")
        self.advance_button = self._button(
            "Advance Emulated Time", lambda: self._advance(self.ms.value())
        )
        for widget in (self.run_button, self.pause_button, self.ms, self.advance_button):
            row.addWidget(widget)
        row.addStretch()
        box.addLayout(row)
        note = self._label(BOUNDARY)
        note.setWordWrap(True)
        box.addWidget(note)
        layout.addWidget(execution)

        middle = QHBoxLayout()
        cpu = QGroupBox("CPU registers")
        grid = QGridLayout(cpu)
        grid.setHorizontalSpacing(14)
        self.values = {}
        names = [(f"{bank}{i}", i, column) for column, bank in enumerate("da") for i in range(8)]
        for name, line, column in (*names, ("pc", 8, 0), ("sr", 8, 1)):
            grid.addWidget(self._label(name.upper(), mono=True), line, 2 * column)
            self.values[name] = value = self._label(mono=True)
            value.setAccessibleName(f"{name.upper()} register")
            value.setMinimumWidth(value.fontMetrics().horizontalAdvance("• 00000000 "))
            grid.addWidget(value, line, 2 * column + 1)
        self.sr = self._label()
        grid.addWidget(self.sr, 9, 0, 1, 5)
        self.taken = self._label()
        grid.addWidget(self.taken, 10, 0, 1, 5)
        grid.setColumnStretch(4, 1)
        middle.addWidget(cpu)
        stack = QGroupBox(f"Stack · {STACK_BYTES} bytes from A7")
        box = QVBoxLayout(stack)
        self.stack = self._label(mono=True)
        self.stack.setAccessibleName("Stack")
        self.stack.setAlignment(Qt.AlignmentFlag.AlignTop)
        metrics = self.stack.fontMetrics()
        self.stack.setMinimumSize(
            metrics.horizontalAdvance("+00  00000000  00000000 "),
            metrics.lineSpacing() * (STACK_BYTES // 4),
        )
        box.addWidget(self.stack)
        middle.addWidget(stack, 1)
        layout.addLayout(middle)

        memory = QGroupBox("Memory · mapped DDR, 40000000–47FFFFFF")
        box = QVBoxLayout(memory)
        row = QHBoxLayout()
        self.address = QLineEdit(f"{DEBUG_DDR_START:08X}")
        self.address.setAccessibleName("Hexadecimal DDR address")
        self.address.setFont(QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont))
        self.address.setValidator(
            QRegularExpressionValidator(QRegularExpression("(0[xX])?[0-9a-fA-F]{1,8}"))
        )
        self.address.returnPressed.connect(self._read_address)
        self.length = QSpinBox(minimum=1, maximum=MAX_DEBUG_BYTES, value=128, suffix=" bytes")
        self.length.setAccessibleName("Bytes to read")
        self.read_button = self._button("Read", self._read_address)
        self.stack_button = self._button("Read at A7", self._read_stack)
        row.addWidget(self._label("Address (hex)"))
        for widget in (self.address, self.length, self.read_button, self.stack_button):
            row.addWidget(widget)
        row.addStretch()
        box.addLayout(row)
        self.memory = self._label(mono=True)
        self.memory.setAccessibleName("Memory bytes")
        self.memory.setAlignment(Qt.AlignmentFlag.AlignTop)
        metrics = self.memory.fontMetrics()
        self.memory.setMinimumSize(
            metrics.horizontalAdvance("0" * (8 + 2 + 47 + 2 + 16 + 1)),
            metrics.lineSpacing() * (MAX_DEBUG_BYTES // 16),
        )
        box.addWidget(self.memory)
        layout.addWidget(memory)

    @staticmethod
    def _label(text="", *, mono=False):
        label = QLabel(text, textFormat=Qt.TextFormat.PlainText)
        label.setTextInteractionFlags(Qt.TextInteractionFlag.NoTextInteraction)
        if mono:
            label.setFont(QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont))
        return label

    @staticmethod
    def _button(text, action):
        button = QPushButton(text, autoDefault=False)
        button.clicked.connect(lambda: action())
        return button

    # -- session --------------------------------------------------------------
    def choose_source(self):
        if self.dialog is not None or self.session is not None:
            return
        dialog = self.dialog = QFileDialog(self, "Open Stock OS 1.13 for debugging")
        dialog.setFileMode(QFileDialog.FileMode.ExistingFile)
        dialog.setNameFilter("Stock OS packages (*.zip *.ZIP *.syx *.SYX)")
        dialog.setSupportedSchemes(["file"])
        dialog.fileSelected.connect(self.select)
        dialog.finished.connect(self._close_dialog)
        dialog.open()

    def _close_dialog(self, result):
        self.dialog.deleteLater()
        self.dialog = None

    def select(self, path):
        if self.session is None and not self.closing:
            self.firmware = path
            self._show_package()
            self._enter("idle", "Start Debug Session boots a disposable device for inspection.")

    def _show_package(self):
        name = "No package selected" if self.firmware is None else Path(self.firmware).name
        self.package.setText(name)

    def start(self):
        """The explicit opt-in. Nothing else enables inspection."""
        if self.session is not None or self.closing or self.firmware is None:
            return
        session = self.session = DebugSession(self.firmware, self.factory, self)
        session.sent.connect(self._receive)
        session.finished.connect(self._finished)  # bound method: runs on the GUI thread
        self._enter("starting", "Verifying stock OS 1.13…")
        session.start()

    def stop(self):
        if self.session is not None and self.phase != "stopping":
            self._enter("stopping", "Ending isolated session…")
            self.session.shutdown()

    def _finished(self):
        session, self.session = self.session, None  # only one exists at a time
        text = "Session ended."
        if session.failure is not None:
            from .desktop import ERROR_LABELS

            text = f"⚠ {ERROR_LABELS.get(session.failure, 'The isolated session failed')}."
        self._enter("ended", text)
        session.deleteLater()
        if self.closing:
            self.close()

    # -- requests -------------------------------------------------------------
    def _advance(self, ms):
        if self.phase == "paused":
            self._clear_memory()  # these bytes are about to become old
            self._enter("running", "Running…" if ms is None else f"Advancing {ms} ms…")
            self.session.advance(ms)

    def pause(self):
        if self.phase == "running":
            self.status.setText("Pausing…")
            self.pause_button.setEnabled(False)
            self.session.pause()

    def _read_address(self):
        if not self.read_button.isEnabled():
            return
        if not self.address.hasAcceptableInput():
            self._refuse("Enter a hexadecimal address with up to eight digits.")
            return
        self._request(int(self.address.text(), 16))

    def _read_stack(self):
        # A7 is not put in the address field, where it could be copied.
        self._request(self.stack_address)

    def _request(self, address):
        size = self.length.value()
        if not (DEBUG_DDR_START <= address and address + size <= DEBUG_DDR_END):
            self._refuse("Outside canonical DDR, 40000000–47FFFFFF. Nothing was read.")
            return
        self.memory.setText("Reading…")
        self._enable(False)
        self.session.read_memory(address, size)

    def _refuse(self, text):
        self.memory.setText(f"⚠ {text}")

    # -- results --------------------------------------------------------------
    def _receive(self, session, item):
        if session is not self.session or self.phase == "stopping":
            return  # an earlier session, or one that is ending
        if isinstance(item, str):
            from .desktop import BOOT_STEPS

            self.status.setText(f"{BOOT_STEPS[item]}…")
            return
        self._show_registers(item)
        if item.running:
            if self.pause_button.isEnabled():
                self.status.setText(f"Running · {item.ms:.3f} emulated ms")
            return
        if item.stack is None:
            self.stack.setText("A7 is outside mapped DDR.")
            self.stack_address = None
        else:
            self.stack_address = item.registers["a7"]
            self.stack.setText(stack_text(self.stack_address, item.stack))
        if item.memory is not None:
            address, data = item.memory
            if data is None:
                self._refuse("That range is not mapped by the guest. Nothing was read.")
            else:
                self.memory.setText(dump_text(address, data))
        label = "Guest halted. Reading stays possible" if item.halted else "Paused"
        self._enter("halted" if item.halted else "paused", f"{label} · {item.ms:.3f} emulated ms")

    def _show_registers(self, item):
        last, self.last = self.last, item
        # The same reading again keeps its marks. Time alone does not prove that
        # nothing ran: the engine credits none to the step in which a guest halts.
        repeated = last is not None and (last.ms, last.registers) == (item.ms, item.registers)
        for name, value in item.registers.items():
            if repeated:
                break
            changed = last is not None and last.registers[name] != value
            label = self.values[name]
            label.setText(f"{'•' if changed else ' '} {value:0{4 if name == 'sr' else 8}X}")
            if label.property("changed") != changed:
                label.setProperty("changed", changed)
                label.style().unpolish(label)
                label.style().polish(label)
        self.sr.setText(status_text(item.registers["sr"]))
        self.taken.setText(f"Read at {item.ms:.3f} ms. • marks a change since the last reading")

    def _clear_memory(self):
        self.stack_address = None
        self.stack.setText("—")
        self.memory.setText("—")

    def _clear(self):
        self.last = None
        for label in self.values.values():
            label.setText("  —")
            label.setProperty("changed", False)
            label.style().unpolish(label)
            label.style().polish(label)
        self.sr.setText("—")
        self.taken.setText("No reading")
        self._clear_memory()

    def _enter(self, phase, text):
        self.phase = phase
        if phase not in ("running", "paused", "halted"):
            self._clear()
        self.status.setText(text)
        self._enable(True)

    def _enable(self, ready):
        paused = ready and self.phase == "paused"
        stopped = self.phase in ("paused", "halted")
        free = self.session is None and not self.closing
        self.open_button.setEnabled(free)
        self.start_button.setEnabled(free and self.firmware is not None)
        self.stop_button.setEnabled(self.session is not None and self.phase != "stopping")
        for widget in (self.run_button, self.ms, self.advance_button):
            widget.setEnabled(paused)
        self.pause_button.setEnabled(self.phase == "running")
        for widget in (self.address, self.length):
            widget.setEnabled(stopped)  # they keep the focus during a read
        self.read_button.setEnabled(ready and stopped)
        self.stack_button.setEnabled(ready and stopped and self.stack_address is not None)

    # -- window ---------------------------------------------------------------
    def reject(self):
        self.close()

    def closeEvent(self, event):
        """Closing ends the session. The window goes once its worker is gone."""
        if self.dialog is not None:
            self.dialog.reject()
        if self.session is not None:
            self.closing = True
            self.stop()
            event.ignore()
            return
        self.closing = False  # the window can be opened again
        self._enable(True)
        event.accept()


def main():
    from .desktop import STYLE as DESKTOP_STYLE

    parser = argparse.ArgumentParser(description="Read-only viewer for a private stock session")
    parser.add_argument("firmware", help="verified stock Model:Cycles OS 1.13 package")
    args = parser.parse_args()
    app = QApplication([sys.argv[0]])
    app.setStyleSheet(DESKTOP_STYLE)
    window = Debugger(firmware=args.firmware)
    window.show()
    window.start()
    try:
        return app.exec()
    finally:
        if window.session is not None:
            window.session.shutdown()
            window.session.wait()


if __name__ == "__main__":
    raise SystemExit(main())
