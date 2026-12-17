"""Modeless view of each virtual device's +Drive. All storage I/O runs off the GUI thread."""

from collections import namedtuple
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from threading import Event

from PySide6.QtCore import QEvent, QRectF, Qt, QTimer
from PySide6.QtGui import QColor, QPainter, QPainterPath
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QFormLayout,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QToolTip,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from .errors import StorageError
from .firmware import READY_TO_BOOT, Catalog, CatalogError
from .storage import NAME_LIMIT, DriveStore

SNAPSHOT_ID = Qt.ItemDataRole.UserRole
USAGE = (
    ("active_bytes", "Active +Drive", "#257de0"),
    ("snapshot_bytes", "Snapshots only", "#f47230"),
    ("unreferenced_bytes", "Earlier saves", "#00b894"),
    ("leftover_bytes", "Interrupted writes", "#f2a600"),
)
REASONS = {
    "manual": "Created by you",
    "reset": "Before factory reset",
    "restore": "Before restore",
    None: "Not recorded",
}
GUEST_FILES = (
    "Guest files: browsing is unavailable. The pinned emulator has no verified reader "
    "for Model:Cycles projects, patterns and sounds."
)

# One queued request. ``change`` marks requests that write to the store.
Job = namedtuple("Job", "future device_id done change")


def size_text(size):
    value = float(size)
    for unit in ("bytes", "KiB", "MiB"):
        if value < 1024:
            return f"{value:.0f} {unit}" if unit == "bytes" else f"{value:.1f} {unit}"
        value /= 1024
    return f"{value:.2f} GiB"


def time_text(value):
    if value is None:
        return "Not recorded"
    return datetime.fromisoformat(value).astimezone().strftime("%Y-%m-%d %H:%M:%S")


def _plain(text="", *, wrap=True):
    label = QLabel(text, textFormat=Qt.TextFormat.PlainText)
    label.setWordWrap(wrap)
    return label


class UsageBar(QWidget):
    """How the allocated space splits. The legend below carries the figures."""

    def __init__(self):
        super().__init__()
        self.setFixedHeight(14)
        self.setMouseTracking(True)
        self.parts = []

    def set_usage(self, usage):
        self.parts = [
            (label, color, usage[key]) for key, label, color in USAGE if usage and usage[key]
        ]
        text = ", ".join(f"{label} {size_text(size)}" for label, _, size in self.parts)
        self.setAccessibleName(f"Allocated space: {text or 'none'}")
        self.update()

    def segments(self):
        total = sum(size for _, _, size in self.parts)
        room = self.width() - 2 * (len(self.parts) - 1)
        smallest = min(4.0, room / max(1, len(self.parts)))
        widths = [max(smallest, room * size / total) for _, _, size in self.parts]
        left = 0.0
        for (label, color, size), width in zip(self.parts, widths, strict=True):
            width *= room / sum(widths)
            yield QRectF(left, 0, width, self.height()), label, color, size
            left += width + 2

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        outline = QPainterPath()
        outline.addRoundedRect(QRectF(self.rect()), 4, 4)
        painter.setClipPath(outline)
        if not self.parts:
            painter.fillRect(self.rect(), QColor("#e2e1da"))
        for rect, _, color, _ in self.segments():
            painter.fillRect(rect, QColor(color))

    def event(self, event):
        if event.type() == QEvent.Type.ToolTip:
            for rect, label, _, size in self.segments():
                if rect.left() <= event.pos().x() <= rect.right() + 2:
                    QToolTip.showText(event.globalPos(), f"{label}: {size_text(size)}", self)
                    return True
            QToolTip.hideText()
            return True
        return super().event(event)


class StorageExplorer(QDialog):
    def __init__(self, owner, catalog=None, store=DriveStore.for_device):
        super().__init__(owner)
        self.owner = owner
        self.catalog = Catalog() if catalog is None else catalog
        self.store = store
        self.pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="Studio storage")
        self.jobs = []
        self.states = {}  # device ID -> last status, or the text of a failed read
        self.verdicts = {}  # device ID -> image states of the last integrity check
        self.progress_text = None
        self.cancelled = Event()
        self.closing = False
        self.dialog = None
        self.session_active = False
        self.setWindowTitle("Storage Explorer")
        self.resize(975, 620)
        self._build()
        self.timer = QTimer(self, interval=50)
        self.timer.timeout.connect(self.poll)
        self.timer.start()
        self.refresh()

    def _build(self):
        layout = QVBoxLayout(self)
        form = QFormLayout()
        self.devices = QComboBox()
        self.devices.setAccessibleName("Virtual device")
        self.devices.currentIndexChanged.connect(self._select)
        self.device_id = QLineEdit(readOnly=True)
        self.device_id.setAccessibleName("Device UUID")
        self.mode = _plain()
        self.active = _plain()
        form.addRow("Virtual device", self.devices)
        form.addRow("Device UUID", self.device_id)
        form.addRow("Storage", self.mode)
        form.addRow("Active +Drive", self.active)
        layout.addLayout(form)

        self.total = _plain()
        layout.addWidget(self.total)
        self.usage = UsageBar()
        layout.addWidget(self.usage)
        legend = QGridLayout()
        legend.setHorizontalSpacing(18)
        self.legend = {}
        for column, (key, label, color) in enumerate(USAGE):
            row = QHBoxLayout()
            row.setSpacing(6)
            swatch = QLabel()
            swatch.setFixedSize(10, 10)
            swatch.setStyleSheet(f"background: {color}; border-radius: 2px;")
            row.addWidget(swatch)
            row.addWidget(_plain(label, wrap=False))
            row.addStretch()
            legend.addLayout(row, 0, column)
            self.legend[key] = _plain(wrap=False)
            legend.addWidget(self.legend[key], 1, column)
        layout.addLayout(legend)

        self.snapshots = QTreeWidget()
        self.snapshots.setRootIsDecorated(False)
        self.snapshots.setAccessibleName("Snapshots")
        self.snapshots.setHeaderLabels(
            ["Name", "Created", "Origin", "Image size", "Allocated", "State", "Snapshot ID"]
        )
        for column, width in enumerate((130, 140, 130, 80, 75, 110, 270)):
            self.snapshots.setColumnWidth(column, width)
        self.snapshots.currentItemChanged.connect(self.update_actions)
        layout.addWidget(self.snapshots, 1)

        create = QHBoxLayout()
        self.name = QLineEdit(maxLength=NAME_LIMIT, placeholderText="Snapshot name (optional)")
        self.name.setAccessibleName("Snapshot name")
        self.create = self._button("Create Snapshot", self._create)
        create.addWidget(self.name, 1)
        create.addWidget(self.create)
        layout.addLayout(create)
        buttons = QHBoxLayout()
        self.restore = self._button("Restore Snapshot…", self._confirm_restore)
        self.reset = self._button("Factory Reset…", self._confirm_reset)
        self.check = self._button("Check Integrity", self._check)
        self.reload = self._button("Refresh", self.refresh)
        for button in (self.restore, self.reset, self.check, self.reload):
            buttons.addWidget(button)
        buttons.addStretch()
        layout.addLayout(buttons)
        self.guest = _plain(GUEST_FILES)
        layout.addWidget(self.guest)
        self.busy = QProgressBar()
        self.busy.setRange(0, 0)
        self.busy.setTextVisible(False)
        self.busy.setFixedHeight(5)
        policy = self.busy.sizePolicy()
        policy.setRetainSizeWhenHidden(True)
        self.busy.setSizePolicy(policy)
        layout.addWidget(self.busy)
        self.status = _plain()
        self.status.setAccessibleName("Storage operation status")
        layout.addWidget(self.status)

    @staticmethod
    def _button(text, action):
        button = QPushButton(text, autoDefault=False)
        button.clicked.connect(lambda: action())
        return button

    # -- requests -------------------------------------------------------------
    def _submit(self, device_id, action, done, *, change=False):
        self.jobs.append(Job(self.pool.submit(action), device_id, done, change))
        self.update_actions()

    def refresh(self):
        """Read the device list again, then the selected device."""
        if not self.closing and not any(job.device_id is None for job in self.jobs):
            self._submit(None, self.catalog.snapshot, self._show_devices)

    def _load(self, device_id):
        if device_id is not None and not self.closing:
            self._submit(
                device_id,
                lambda: self.store(device_id).status(),
                lambda state: self._set_state(device_id, state),
            )

    def _change(self, device_id, action, message):
        """Run one write, then read the state that it left."""

        def work():
            store = self.store(device_id)
            action(store)
            return store.status()

        def done(state):
            self._set_state(device_id, state)
            self._say(device_id, message, good=True)

        self._submit(device_id, work, done, change=True)

    def _create(self):
        device_id, name = self.devices.currentData(), self.name.text()
        if self._may_change(device_id):
            self._change(device_id, lambda store: store.snapshot(name), "Snapshot created.")
            self.name.clear()

    def _check(self):
        device_id = self.devices.currentData()
        if device_id is None or self.jobs or self.closing:
            return
        store = self.store(device_id)

        def progress(done, total):
            self.progress_text = f"Checking image {done + 1} of {total}…"

        def work():
            return store.check(progress, self.cancelled.is_set), store.status()

        def done(outcome):
            report, state = outcome
            self._set_state(device_id, state)
            if report is None:
                return
            self.verdicts[device_id] = report["images"]
            self._show_state()
            bad = sum(result != "ok" for result in report["images"].values())
            count = len(report["images"])
            if bad:
                self._say(device_id, f"{bad} of {count} images are missing, damaged or unreadable.")
            else:
                self._say(device_id, f"All {count} stored images match their SHA-256.", good=True)

        self._submit(device_id, work, done)

    # -- confirmation ---------------------------------------------------------
    def _confirm(self, title, text, accept, action):
        if self.dialog is not None:
            return
        box = self.dialog = QMessageBox(self)
        box.setWindowTitle(title)
        box.setIcon(QMessageBox.Icon.Warning)
        box.setTextFormat(Qt.TextFormat.PlainText)
        box.setText(text)
        confirm = box.addButton(accept, QMessageBox.ButtonRole.DestructiveRole)
        cancel = box.addButton(QMessageBox.StandardButton.Cancel)
        box.setDefaultButton(cancel)
        box.setEscapeButton(cancel)

        def finished():
            chosen = box.clickedButton() is confirm
            box.deleteLater()
            self.dialog = None
            self.update_actions()
            if chosen and not self.closing:
                action()

        box.finished.connect(finished)
        box.open()
        self.update_actions()

    def _confirm_restore(self):
        # The dialog stays bound to this device and snapshot.
        device_id, snapshot = self.devices.currentData(), self._snapshot_id()
        if snapshot is None or not self._may_change(device_id):
            return
        entry = self.states[device_id]["snapshots"][snapshot]
        self._confirm(
            "Restore Snapshot",
            f"Replace the active +Drive of “{self.devices.currentText()}”?\n\n"
            f"Snapshot: {entry['name'] or 'Unnamed'}, {time_text(entry['created'])}\n{snapshot}\n\n"
            "The current state is kept as a new snapshot first.",
            "Restore Snapshot",
            lambda: self._apply(
                device_id, lambda store: store.restore(snapshot), "Snapshot restored."
            ),
        )

    def _confirm_reset(self):
        device_id = self.devices.currentData()
        if not self._may_change(device_id):
            return
        self._confirm(
            "Factory Reset",
            f"Reset the virtual +Drive of “{self.devices.currentText()}”?\n\n"
            "The next persistent launch starts with a blank +Drive, and the stock firmware "
            "installs its factory content. The current state is kept as a new snapshot first.",
            "Factory Reset",
            lambda: self._apply(device_id, lambda store: store.reset(), "Virtual +Drive reset."),
        )

    def _apply(self, device_id, action, message):
        # Reads may be queued by now. Writes run after them, in order.
        if not self.owner.storage_in_use(device_id) and not self.changing(device_id):
            message += " The previous state was kept as a snapshot."
            self._change(device_id, action, message)
        else:
            self._say(device_id, "The +Drive is in use now. Nothing was changed.")

    def _may_change(self, device_id):
        return (
            device_id is not None
            and not self.closing
            and not self.jobs
            and not self.owner.storage_in_use(device_id)
        )

    def changing(self, device_id):
        """True while a write to this device's store is queued or running."""
        return any(job.change and job.device_id == device_id for job in self.jobs)

    # -- results --------------------------------------------------------------
    def poll(self):
        while self.jobs and self.jobs[0].future.done():
            job = self.jobs.pop(0)
            self.progress_text = None
            try:
                result = job.future.result()
            except Exception as exc:
                self._failed(job, exc)
            else:
                if not self.closing:
                    job.done(result)
        self.update_actions()

    def _failed(self, job, exc):
        known = isinstance(exc, (StorageError, CatalogError))
        text = str(exc) if known else "The storage operation failed"
        text = f"{text[:1].upper()}{text[1:].rstrip('.')}."
        self._say(job.device_id, text)
        if job.change:
            self._load(job.device_id)  # show what is stored now
        elif job.device_id is not None:
            self._set_state(job.device_id, text)

    def _say(self, device_id, text, *, good=False):
        name = self.devices.itemText(self.devices.findData(device_id)) if device_id else ""
        self.status.setText(f"{'✓' if good else '⚠'} {name + ': ' if name else ''}{text}")

    def _show_devices(self, data):
        selected = self.devices.currentData()
        self.devices.blockSignals(True)
        self.devices.clear()
        for device in data.devices:
            self.devices.addItem(device.name, device.id)
        if selected is not None:
            # Never move to another device silently.
            self.devices.setCurrentIndex(self.devices.findData(selected))
        self.devices.blockSignals(False)
        self._select()

    def _select(self):
        device_id = self.devices.currentData()
        self.device_id.setText(device_id or "")
        self._show_state()
        self._load(device_id)

    def _set_state(self, device_id, state):
        """Store a result under its own device, whichever one is shown now."""
        self.states[device_id] = state
        self.verdicts.pop(device_id, None)
        if device_id == self.devices.currentData():
            self._show_state()

    def _image_state(self, image):
        if image is None:
            return "Blank +Drive"
        verdict = self.verdicts.get(self.devices.currentData(), {}).get(image["sha256"])
        if image["problem"] or verdict in ("missing", "damaged", "unreadable"):
            return "⚠ " + (image["problem"] or verdict).capitalize()
        return "✓ Verified" if verdict == "ok" else "Not checked"

    def _show_state(self):
        device_id = self.devices.currentData()
        state = self.states.get(device_id)
        usable = isinstance(state, dict)
        if device_id is None:
            mode = "Add a virtual device in the Firmware Manager first."
            if self.devices.count():
                mode = "Select a virtual device."
        elif device_id not in self.states:
            mode = "Reading…"
        elif state is None:
            mode = "Disposable. No persistent +Drive has been saved for this device."
        elif not usable:
            mode = f"Unavailable. {state}"
        else:
            mode = "Persistent. Launches stay disposable unless you select the persistent +Drive."
        self.mode.setText(mode)
        active = state["active"] if usable else None
        if active is not None:
            changed = time_text(state["changed"])
            text = (
                f"{self._image_state(active)} · image {size_text(active['logical_bytes'])}, "
                f"{size_text(active['allocated_bytes'])} allocated · changed {changed}"
            )
        else:
            text = "None. The next persistent launch starts with a blank +Drive." if usable else "—"
        self.active.setText(text)
        self.total.setText(
            f"Space used on this computer: {size_text(state['allocated_bytes'])}"
            if usable
            else "Space used on this computer: —"
        )
        self.usage.set_usage(state if usable else None)
        for key, label in self.legend.items():
            label.setText(size_text(state[key]) if usable else "—")
        self._show_snapshots(state["snapshots"] if usable else {})
        self.update_actions()

    def _show_snapshots(self, snapshots):
        selected = self._snapshot_id()
        self.snapshots.blockSignals(True)
        self.snapshots.clear()
        newest = sorted(  # the index keeps creation order for equal times
            reversed(snapshots.items()),
            key=lambda item: self._when(item[1]["created"]),
            reverse=True,
        )
        for key, entry in newest:
            image = entry["image"]
            item = QTreeWidgetItem(
                self.snapshots,
                [
                    entry["name"] or "Unnamed",
                    time_text(entry["created"]),
                    REASONS[entry["reason"]],
                    size_text(image["logical_bytes"]) if image else "—",
                    size_text(image["allocated_bytes"]) if image else "—",
                    self._image_state(image),
                    key,
                ],
            )
            item.setData(0, SNAPSHOT_ID, key)
            if not entry["verified"]:
                item.setToolTip(5, "The image could not be verified when this snapshot was made.")
            if key == selected:
                self.snapshots.setCurrentItem(item)
        self.snapshots.blockSignals(False)

    @staticmethod
    def _when(created):
        return datetime.fromisoformat(created).timestamp() if created else 0.0

    def _snapshot_id(self):
        item = self.snapshots.currentItem()
        return item.data(0, SNAPSHOT_ID) if item is not None else None

    def update_actions(self):
        device_id = self.devices.currentData()
        state = self.states.get(device_id)
        stored = isinstance(state, dict)
        active = stored and state["active"] is not None
        in_use = device_id is not None and self.owner.storage_in_use(device_id)
        free = self._may_change(device_id) and self.dialog is None
        self.name.setEnabled(free and active)
        self.create.setEnabled(free and active)
        self.reset.setEnabled(free and active)
        self.restore.setEnabled(free and self._snapshot_id() is not None)
        self.check.setEnabled(stored and not self.jobs and not self.closing)
        self.reload.setEnabled(not self.jobs and not self.closing)
        self.devices.setEnabled(self.devices.count() > 0 and not self.closing)
        self.busy.setVisible(bool(self.jobs))
        if self.progress_text is not None:
            self.status.setText(self.progress_text)
        elif any(job.change for job in self.jobs):
            self.status.setText("Verifying and updating the virtual +Drive…")
        self.active.setToolTip(
            "A running session uses this +Drive. The last saved state is shown." if in_use else ""
        )
        tip = "End the session that uses this +Drive first." if in_use else ""
        for button in (self.create, self.restore, self.reset):
            button.setToolTip(tip)

    # -- owner ----------------------------------------------------------------
    def observe(self, view):
        """Read again after a session that may have saved a +Drive."""
        active = view.phase not in READY_TO_BOOT
        if self.session_active and not active:
            self._load(self.devices.currentData())
        self.session_active = active

    def shutdown(self):
        self.closing = True
        self.cancelled.set()  # ends an integrity check; writes always finish
        if self.dialog is not None:
            self.dialog.reject()
        self.close()

    def finish_shutdown(self):
        if self.jobs:
            return False
        self.timer.stop()
        self.pool.shutdown(wait=False)
        return True
