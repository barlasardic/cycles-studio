"""Modeless desktop catalog. All package and catalog I/O runs off the GUI thread."""

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QPushButton,
    QTabWidget,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from .firmware import (
    BOOT_RESULTS,
    NOT_CHECKED,
    PENDING,
    VERIFIED,
    Catalog,
    CatalogError,
    CatalogView,
    PackageCheck,
    comparison_report,
    path_checks,
    utc_now,
    validation_report,
)

ITEM_ID = Qt.ItemDataRole.UserRole


def _button(text, action):
    button = QPushButton(text)
    button.clicked.connect(action)
    return button


def _report():
    report = QPlainTextEdit()
    report.setReadOnly(True)
    return report


def _choose(combo, data):
    """Select exactly this entry. Show nothing rather than a different one."""
    combo.setCurrentIndex(combo.findData(data))


class FirmwareManager(QDialog):
    def __init__(self, owner, catalog=None):
        super().__init__(owner)
        self.owner = owner
        self.catalog = Catalog() if catalog is None else catalog
        self.data = CatalogView()
        self.checks = {}  # latest PackageCheck per package ID, for this window only
        self.pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="Studio catalog")
        self.job = None
        self.writes = []
        self.active = None
        self.closing = False
        self.dialog = None
        self.setWindowTitle("Firmware Manager")
        self.resize(720, 525)
        self._build()
        self.timer = QTimer(self, interval=50)
        self.timer.timeout.connect(self.poll)
        self.timer.start()
        self._submit(self.catalog.snapshot, self.show_catalog)

    def _build(self):
        layout = QVBoxLayout(self)
        tabs = QTabWidget()
        self.tabs = tabs
        layout.addWidget(tabs)
        self._packages()
        self._devices()
        self.history = _report()
        tabs.addTab(self.history, "Boot History")
        self.status = QLabel(textFormat=Qt.TextFormat.PlainText)
        self.status.setWordWrap(True)
        layout.addWidget(self.status)

    def _packages(self):
        page = QWidget()
        layout = QVBoxLayout(page)
        self.packages = QTreeWidget()
        self.packages.setHeaderLabels(["Local package", "Cataloged identity", "Current file"])
        self.packages.setColumnWidth(0, 300)
        self.packages.setColumnWidth(1, 190)
        self.packages.currentItemChanged.connect(self._show_package)
        layout.addWidget(self.packages)
        self.path = QLineEdit(readOnly=True)
        self.path.setAccessibleName("Selected package path")
        layout.addWidget(self.path)
        layout.addWidget(QLabel("Adding a package saves its local path and SHA-256."))
        buttons = QHBoxLayout()
        self.add_package = _button("Add Package…", self._choose_package)
        self.recheck = _button("Recheck Package", self._recheck)
        self.remove_package = _button("Remove Package", self._remove_package)
        for button in (self.add_package, self.recheck, self.remove_package):
            buttons.addWidget(button)
        buttons.addStretch()
        layout.addLayout(buttons)
        compare = QHBoxLayout()
        self.other_package = QComboBox()
        self.other_package.setAccessibleName("Comparison package")
        self.compare = _button("Compare Packages", self._compare_packages)
        compare.addWidget(self.other_package, 1)
        compare.addWidget(self.compare)
        layout.addLayout(compare)
        self.package_report = _report()
        layout.addWidget(self.package_report)
        self.tabs.addTab(page, "Packages")

    def _devices(self):
        page = QWidget()
        layout = QVBoxLayout(page)
        form = QFormLayout()
        self.devices = QComboBox()
        self.devices.currentIndexChanged.connect(self._show_device)
        self.device_name = QLineEdit(maxLength=80)
        self.device_name.textChanged.connect(self.update_actions)
        self.device_id = QLineEdit(readOnly=True)
        self.device_firmware = QComboBox()
        self.device_firmware.currentIndexChanged.connect(self.update_actions)
        self.persistent = QCheckBox("Use this device’s persistent +Drive for this launch")
        for label, widget in (
            ("Virtual device", self.devices),
            ("Name", self.device_name),
            ("Device UUID", self.device_id),
            ("Stock package", self.device_firmware),
        ):
            form.addRow(label, widget)
        form.addRow(self.persistent)
        layout.addLayout(form)
        buttons = QHBoxLayout()
        self.new_device = _button("Add Device", self._save_device)
        self.save_device = _button("Save Changes", self._save_device)
        self.discard = _button("Discard Changes", self._show_device)
        self.boot = _button("Boot Selected Device", self._boot_device)
        for button in (self.new_device, self.save_device, self.discard, self.boot):
            buttons.addWidget(button)
        buttons.addStretch()
        layout.addLayout(buttons)
        self.unsaved = QLabel(
            "Unsaved device changes. Save or discard them before booting or switching devices."
        )
        self.unsaved.setWordWrap(True)
        layout.addWidget(self.unsaved)
        layout.addStretch()
        self.tabs.addTab(page, "Virtual Devices")

    def _submit(self, action, done):
        if self.job is None and not self.closing:
            self.job = (self.pool.submit(action), done)
            self.status.setText("Working…")
            self.update_actions()

    def _change(self, action):
        def work():
            selection = action()
            return self.catalog.snapshot(), selection

        self._submit(work, lambda outcome: self.show_catalog(*outcome))

    def _record(self, launch, phase, error=None):
        def work():
            self.catalog.record_boot(launch, phase, error)
            return self.catalog.snapshot().events

        self.writes.append(self.pool.submit(work))

    @staticmethod
    def _message(exc):
        if isinstance(exc, CatalogError):
            return str(exc)
        return "The firmware catalog operation failed."

    def poll(self):
        if self.job is not None and self.job[0].done():
            future, done = self.job
            self.job = None
            try:
                result = future.result()
            except Exception as exc:
                self.status.setText(self._message(exc))
            else:
                self.status.clear()
                if not self.closing:
                    done(result)
        while self.writes and self.writes[0].done():
            try:
                self.show_history(self.writes.pop(0).result())
            except Exception as exc:
                self.status.setText(self._message(exc))
        self.update_actions()

    def shutdown(self):
        self.closing = True
        if self.dialog is not None:
            self.dialog.reject()
        self.close()

    def finish_shutdown(self):
        if self.job is not None or self.writes:
            return False
        self.timer.stop()
        self.pool.shutdown(wait=False)
        return True

    def show_catalog(self, data, saved_device=None):
        """Show new data. Unsaved edits survive unless they were just saved."""
        package_id = self._package_id()
        device_id = saved_device or self.devices.currentData()
        draft = None
        if saved_device is None and (device_id is None or self.device_changed()):
            draft = self.device_name.text(), self.device_firmware.currentData()
        persistent = saved_device is None and self.persistent.isChecked()
        self.data = data
        known = {item.id for item in data.firmware}
        self.checks = {key: check for key, check in self.checks.items() if key in known}
        for widget in (self.packages, self.devices, self.device_firmware):
            widget.blockSignals(True)
        self.packages.clear()
        self.devices.clear()
        self.other_package.clear()
        self.device_firmware.clear()
        for group in (True, False):
            title = "Cataloged as verified stock" if group else "Unverified packages"
            parent = QTreeWidgetItem(self.packages, [title])
            parent.setFlags(parent.flags() & ~Qt.ItemFlag.ItemIsSelectable)
            parent.setExpanded(True)
            for item in data.firmware:
                if item.stock != group:
                    continue
                state = self._check(item).state
                entry = QTreeWidgetItem(parent, [item.label, item.compatibility, state])
                entry.setData(0, ITEM_ID, item.id)
                if item.id == package_id or self.packages.currentItem() is None:
                    self.packages.setCurrentItem(entry)
                text = f"{item.label} · {item.sha256[:12]}"
                self.other_package.addItem(text, item.id)
                if item.stock:
                    self.device_firmware.addItem(text, item.id)
        self.devices.addItem("New virtual device", None)
        for device in data.devices:
            self.devices.addItem(device.name, device.id)
        if device_id is None or self.devices.findData(device_id) >= 0:
            self.devices.setCurrentIndex(self.devices.findData(device_id) if device_id else 0)
        else:  # the device was removed elsewhere
            draft, persistent = None, False
        for widget in (self.packages, self.devices, self.device_firmware):
            widget.blockSignals(False)
        self._show_package()
        self._show_device()
        if draft is not None:
            name, firmware_id = draft
            self.device_name.setText(name)
            if firmware_id is not None:
                _choose(self.device_firmware, firmware_id)
        self.persistent.setChecked(persistent)
        self.show_history(data.events)

    def show_history(self, events):
        lines = []
        for event in events:
            detail = BOOT_RESULTS.get(event.result, "Unknown session result")
            if event.error:
                detail += f" ({event.error})"
            lines.append(
                f"{event.when}  {detail}\nDevice {event.device_id}\nPackage SHA-256 {event.sha256}"
            )
        self.history.setPlainText("\n\n".join(lines) or "No managed boots recorded.")

    def _package_id(self):
        item = self.packages.currentItem()
        return item.data(0, ITEM_ID) if item is not None else None

    def _firmware(self, firmware_id):
        return next((item for item in self.data.firmware if item.id == firmware_id), None)

    def _check(self, item):
        return self.checks.get(item.id) or PackageCheck(item.id, NOT_CHECKED)

    def _set_checks(self, checks):
        """Record results under their own packages, whichever one is selected now."""
        self.checks |= checks
        for group in range(self.packages.topLevelItemCount()):
            parent = self.packages.topLevelItem(group)
            for row in range(parent.childCount()):
                check = checks.get(parent.child(row).data(0, ITEM_ID))
                if check is not None:
                    parent.child(row).setText(2, check.state)
        if self._package_id() in checks:
            self._show_package()

    def _apply_reading(self, path, check):
        """A reading of a path replaces the results of all records of that path."""
        self._set_checks(path_checks(self.data.firmware, path, check))

    def _show_package(self):
        item = self._firmware(self._package_id())
        self.path.setText(item.path if item else "")
        self.package_report.setPlainText(validation_report(item, self._check(item)) if item else "")
        self.update_actions()

    def _device(self):
        device_id = self.devices.currentData()
        return next((item for item in self.data.devices if item.id == device_id), None)

    def device_changed(self):
        """True when the form differs from the saved device that it edits."""
        device = self._device()
        return device is not None and (
            self.device_name.text().strip() != device.name
            or self.device_firmware.currentData() != device.firmware_id
        )

    def _show_device(self):
        device = self._device()
        self.device_name.setText(device.name if device else "")
        self.device_id.setText(device.id if device else "")
        if device:
            _choose(self.device_firmware, device.firmware_id)
        self.persistent.setChecked(False)
        self.update_actions()

    def update_actions(self):
        idle = self.job is None and not self.closing
        changed = self.device_changed()
        package = self._package_id() is not None
        device = self.devices.currentData() is not None
        has_stock = self.device_firmware.count() > 0
        self.add_package.setEnabled(idle and self.dialog is None)
        self.packages.setEnabled(idle)
        self.other_package.setEnabled(idle)
        # Locked while an edit is open, so that switching cannot discard it. A
        # device whose package is no longer selectable does not lock the list.
        selectable = self.device_firmware.currentData() is not None
        self.devices.setEnabled(idle and not (changed and selectable))
        self.device_firmware.setEnabled(idle and has_stock)
        self.device_name.setEnabled(idle and has_stock)
        self.recheck.setEnabled(idle and package)
        self.remove_package.setEnabled(idle and package)
        self.compare.setEnabled(idle and package and bool(self.other_package.count()))
        self.new_device.setEnabled(idle and has_stock and not device)
        self.save_device.setEnabled(idle and has_stock and device)
        self.discard.setEnabled(idle and changed)
        self.unsaved.setVisible(changed)
        self.persistent.setEnabled(idle and device)
        self.boot.setEnabled(
            idle
            and device
            and not changed
            and self.active is None
            and self.owner.can_start_managed()
        )

    def _choose_package(self):
        if self.dialog is not None:
            return
        dialog = self.dialog = QFileDialog(self, "Add Local Firmware Package")
        dialog.setFileMode(QFileDialog.FileMode.ExistingFile)
        dialog.setNameFilter("Firmware packages (*.zip *.ZIP *.syx *.SYX)")
        dialog.setSupportedSchemes(["file"])
        dialog.fileSelected.connect(self._add_package)
        dialog.finished.connect(self._forget_dialog)
        dialog.open()
        self.update_actions()

    def _forget_dialog(self):
        self.dialog.deleteLater()
        self.dialog = None
        self.update_actions()

    def _add_package(self, path):
        path = str(Path(path).absolute())

        def work():
            try:
                check = self.catalog.add_firmware(path)
            except CatalogError as exc:
                if exc.state is None:
                    raise
                # The file was not added, but it was read.
                return PackageCheck(None, exc.state, str(exc), utc_now()), None
            return check, self.catalog.snapshot()

        def done(outcome):
            check, data = outcome
            if data is not None:
                self.show_catalog(data)
            else:
                self.status.setText(check.message)
            self._apply_reading(path, check)

        self._submit(work, done)

    def _recheck(self):
        item = self._firmware(self._package_id())
        if item is None or self.job is not None or self.closing:
            return

        def done(check):
            self._apply_reading(item.path, check)
            self.status.setText(f"{item.label} · {check.state}. {check.message}".rstrip())

        self._submit(lambda: self.catalog.check(item), done)
        self._set_checks({item.id: PackageCheck(item.id, PENDING)})

    def _remove_package(self):
        item_id = self._package_id()
        self._change(lambda: self.catalog.remove_firmware(item_id))

    def _compare_packages(self):
        left = self._firmware(self._package_id())
        right = self._firmware(self.other_package.currentData())
        self.package_report.setPlainText(
            comparison_report(left, right, self._check(left), self._check(right))
        )

    def _save_device(self):
        name = self.device_name.text()
        firmware = self.device_firmware.currentData()
        device = self.devices.currentData()
        self._change(lambda: self.catalog.save_device(name, firmware, device))

    def _boot_device(self):
        device = self._device()
        if device is None or self.device_changed():
            self.status.setText("Save or discard the device changes before booting.")
            return
        device_id, firmware_id = device.id, device.firmware_id
        package = self._firmware(firmware_id)
        persistent = self.persistent.isChecked()
        self.persistent.setChecked(False)

        def work():
            try:
                launch = self.catalog.prepare_launch(device_id, firmware_id)
            except CatalogError as exc:
                check = exc.state and PackageCheck(
                    firmware_id, exc.state, str(exc), utc_now(), exc.current
                )
                return exc, self.catalog.snapshot(), check
            check = PackageCheck(firmware_id, VERIFIED, when=utc_now(), current=package)
            storage = None
            if persistent:
                from .storage import DriveStore

                storage = DriveStore.for_device(device_id)
            return launch, storage, check

        self._submit(work, lambda checked: self._launch(device, package, *checked))

    def _launch(self, device, package, launch, outcome, check):
        if check:
            self._apply_reading(package.path, check)
        if isinstance(launch, CatalogError):
            self.show_catalog(outcome)
            self.status.setText(str(launch))
            return
        if self._device() != device or self.device_changed():
            self.status.setText("The selection changed during validation. Nothing was started.")
            return
        if not self.owner.start_managed(launch, outcome):
            self.status.setText(
                "End the current session or storage operation before starting this virtual device."
            )
            return
        self.active = launch, False
        self._record(launch, "starting")
        self.status.setText("Managed boot requested.")

    def observe(self, view):
        if self.active is None:
            return
        launch, ready = self.active
        if view.phase == "ready" and not ready:
            self.active = launch, True
            self._record(launch, "ready")
        elif view.phase in {"failed", "stopped"}:
            phase = "cancelled" if view.phase == "stopped" and not ready else view.phase
            self._record(launch, phase, view.error)
            self.active = None
