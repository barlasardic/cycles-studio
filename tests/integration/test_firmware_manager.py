"""Firmware manager tests. Only the independently opted-in case runs a stock guest."""

import hashlib
import os
import sqlite3
import sys
import tempfile
import threading
import unittest
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from cycles_studio import firmware  # noqa: E402
from cycles_studio.adapter import EmulatorSession  # noqa: E402
from tests.integration.test_desktop import DesktopCase, FakeSession  # noqa: E402


class FirmwareManagerCase(DesktopCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        state = self.root / "state"
        patcher = patch.dict(os.environ, {"XDG_STATE_HOME": str(state)})
        patcher.start()
        self.addCleanup(patcher.stop)

    def open_manager(self, factory):
        window = self.use_window(factory)
        window.firmware_button.click()
        self.manager = window.firmware_manager
        self.until(lambda: self.manager.job is None)
        self.assertTrue(self.manager.isVisible())
        self.assertFalse(self.manager.isModal())
        return window

    def add_device(self, path):
        self.manager._add_package(str(path))
        self.until(lambda: self.manager.job is None)
        self.assertEqual(len(self.manager.data.firmware), 1)
        self.assertTrue(self.manager.data.firmware[0].stock, self.manager.status.text())
        self.manager.device_name.setText("Test virtual device")
        self.manager.new_device.click()
        self.until(lambda: self.manager.job is None and bool(self.manager.device_id.text()))
        return self.manager.device_id.text()


class FirmwareManagerOffscreen(FirmwareManagerCase):
    def test_modeless_metadata_background_jobs_and_managed_session(self):
        source = self.root / "<test package>.syx"
        source.write_bytes(b"stock gate fixture")
        digest = hashlib.sha256(source.read_bytes()).digest()
        gates, launches = [], []

        def gate(source):
            gates.append(threading.get_ident())
            return source.read_bytes(), digest

        class RecordingSession(FakeSession):
            def start(self, progress, cancel, *, expected_sha256=None):
                launches.append((self.path, expected_sha256))
                return super().start(progress, cancel)

        with patch.object(firmware, "stock_gate", return_value=SimpleNamespace(stock_bytes=gate)):
            window = self.open_manager(RecordingSession)
            self.assertFalse(firmware.state_folder().exists())
            virtual_device = self.add_device(source)
            self.assertEqual(self.manager.path.text(), str(source))
            self.assertEqual(launches, [])
            self.assertTrue(window.open_button.isEnabled())
            self.manager.close()
            self.assertIs(window.open_firmware_manager(), self.manager)

            self.manager.boot.click()
            self.phase("ready")
            self.assertNotIn(threading.get_ident(), gates)
            self.assertEqual(launches, [(source, digest.hex())])
            self.assertEqual(window.storage_status.text(), "Disposable virtual storage")
            window.stop()
            self.phase("stopped")
            self.close_window()

        events = firmware.Catalog().snapshot().events
        self.assertEqual([event.result for event in events], ["stopped", "ready", "starting"])
        self.assertEqual({event.device_id for event in events}, {virtual_device})
        self.assertNotIn(str(source), self.manager.history.toPlainText())


class ManagedSession(FakeSession):
    """Records what the isolated launcher is asked to start."""

    launches = []

    def start(self, progress, cancel, *, expected_sha256=None, storage=None):
        self.launches.append((self.path.name, expected_sha256, storage))
        return super().start(progress, cancel)


class FirmwareManagerState(FirmwareManagerCase):
    """Unsaved edits and validation results, with synthetic stock packages."""

    def setUp(self):
        super().setUp()
        self.hold = None
        self.entered = threading.Event()

        def gate(source):
            data = source.read_bytes()
            if not data.startswith(b"synthetic stock"):
                raise ValueError("unverified fixture")
            if self.hold is not None:
                self.entered.set()
                self.hold.wait(5)
            return data, hashlib.sha256(data).digest()

        patcher = patch.object(
            firmware, "stock_gate", return_value=SimpleNamespace(stock_bytes=gate)
        )
        patcher.start()
        self.addCleanup(patcher.stop)
        self.launches = ManagedSession.launches = []
        self.window = self.open_manager(ManagedSession)
        self.a = self.add_package("a.syx", b"synthetic stock A")
        self.b = self.add_package("b.syx", b"synthetic stock B")

    def idle(self):
        self.until(lambda: self.manager.job is None)

    def add_package(self, name, data):
        path = self.root / name
        path.write_bytes(data)
        self.manager._add_package(str(path))
        self.idle()
        digest = hashlib.sha256(data).hexdigest()
        return next(item for item in self.manager.data.firmware if item.sha256 == digest)

    def choose(self, combo, data):
        index = combo.findData(data) if data is not None else 0
        self.assertGreaterEqual(index, 0)
        combo.setCurrentIndex(index)

    def new_device(self, name, package):
        self.choose(self.manager.devices, None)
        self.manager.device_name.setText(name)
        self.choose(self.manager.device_firmware, package.id)
        self.manager.new_device.click()
        self.idle()
        return self.manager.device_id.text()

    def select_package(self, package):
        tree = self.manager.packages
        for group in range(tree.topLevelItemCount()):
            parent = tree.topLevelItem(group)
            for row in range(parent.childCount()):
                if parent.child(row).data(0, 0x0100) == package.id:
                    tree.setCurrentItem(parent.child(row))
        self.assertEqual(self.manager._package_id(), package.id)

    def recheck(self, package):
        self.select_package(package)
        self.manager.recheck.click()
        self.idle()
        return self.manager.package_report.toPlainText()

    def finish_session(self):
        self.phase("ready")
        self.window.stop()
        self.phase("stopped")
        self.until(lambda: self.manager.active is None and not self.manager.writes)

    def test_unsaved_package_blocks_boot_until_saved_or_reverted(self):
        manager = self.manager
        device = self.new_device("Device", self.a)
        self.assertTrue(manager.boot.isEnabled())
        self.assertTrue(manager.unsaved.isHidden())

        self.choose(manager.device_firmware, self.b.id)
        # Blocked in the same event, without waiting for a timer.
        self.assertFalse(manager.boot.isEnabled())
        self.assertFalse(manager.unsaved.isHidden())
        manager.boot.click()
        manager._boot_device()  # a click that was already being delivered
        self.assertIsNone(manager.job)
        self.assertEqual(self.launches, [])

        self.choose(manager.device_firmware, self.a.id)
        self.assertTrue(manager.boot.isEnabled())
        manager.boot.click()
        self.idle()
        self.finish_session()
        self.assertEqual(self.launches, [("a.syx", self.a.sha256, None)])

        self.choose(manager.device_firmware, self.b.id)
        manager.save_device.click()
        self.idle()
        self.assertEqual(manager.device_id.text(), device)
        self.assertEqual(manager.device_firmware.currentData(), self.b.id)
        manager.boot.click()
        self.idle()
        self.finish_session()
        self.assertEqual(self.launches[1:], [("b.syx", self.b.sha256, None)])
        self.assertEqual({event.device_id for event in manager.data.events}, {device})

    def test_name_edits_survive_background_updates_and_block_boot(self):
        manager = self.manager
        first = self.new_device("First", self.a)
        self.new_device("Second", self.b)
        self.choose(manager.devices, first)
        manager.device_name.setText("Renamed")
        self.assertFalse(manager.boot.isEnabled())
        self.assertFalse(manager.devices.isEnabled())
        self.choose(manager.device_firmware, self.b.id)
        self.add_package("c.syx", b"synthetic stock C")
        self.assertEqual(manager.device_id.text(), first)
        self.assertEqual(manager.device_name.text(), "Renamed")
        self.assertEqual(manager.device_firmware.currentData(), self.b.id)
        self.assertFalse(manager.boot.isEnabled())

        manager.close()
        self.assertIs(self.window.open_firmware_manager(), manager)
        self.assertEqual(manager.device_name.text(), "Renamed")
        self.assertFalse(manager.boot.isEnabled())

        manager.discard.click()
        self.assertEqual(manager.device_name.text(), "First")
        self.assertEqual(manager.device_firmware.currentData(), self.a.id)
        self.assertTrue(manager.devices.isEnabled())
        self.assertTrue(manager.boot.isEnabled())
        saved = {device.id: device for device in firmware.Catalog().snapshot().devices}
        self.assertEqual((saved[first].name, saved[first].firmware_id), ("First", self.a.id))

    def test_switching_devices_shows_and_boots_the_new_selection(self):
        manager = self.manager
        first = self.new_device("First", self.a)
        second = self.new_device("Second", self.b)
        self.choose(manager.devices, first)
        self.choose(manager.device_firmware, self.b.id)
        self.choose(manager.devices, second)  # past the locked list
        self.assertEqual(manager.device_name.text(), "Second")
        self.assertEqual(manager.device_firmware.currentData(), self.b.id)
        self.assertTrue(manager.boot.isEnabled())
        self.choose(manager.devices, first)
        self.assertEqual(manager.device_firmware.currentData(), self.a.id)
        manager.boot.click()
        self.idle()
        self.finish_session()
        self.assertEqual(self.launches, [("a.syx", self.a.sha256, None)])

    def test_unlisted_package_is_never_shown_as_another_one(self):
        manager = self.manager
        self.new_device("Device", self.a)
        with closing(sqlite3.connect(firmware.state_folder() / "firmware.sqlite3")) as db, db:
            db.execute("UPDATE firmware SET stock = 0 WHERE id = ?", (self.a.id,))
        self.add_package("c.syx", b"synthetic stock C")
        self.assertIsNone(manager.device_firmware.currentData())
        self.assertFalse(manager.boot.isEnabled())
        self.assertTrue(manager.devices.isEnabled())
        self.choose(manager.device_firmware, self.b.id)
        manager.save_device.click()
        self.idle()
        self.assertTrue(manager.boot.isEnabled())

    def test_persistent_drive_stays_with_the_booted_uuid(self):
        manager = self.manager
        first = self.new_device("First", self.a)
        second = self.new_device("Second", self.a)
        manager.persistent.setChecked(True)
        self.choose(manager.devices, first)
        self.assertFalse(manager.persistent.isChecked())
        manager.persistent.setChecked(True)
        self.choose(manager.device_firmware, self.b.id)
        manager.save_device.click()
        self.idle()
        self.assertEqual(manager.device_id.text(), first)
        self.assertFalse(manager.persistent.isChecked())
        manager.persistent.setChecked(True)
        manager.boot.click()
        self.idle()
        self.phase("ready")
        self.assertEqual(self.window.storage_status.text(), "Persistent virtual +Drive")
        self.finish_session()
        name, digest, storage = self.launches[0]
        self.assertEqual((name, digest), ("b.syx", self.b.sha256))
        self.assertEqual(storage.device_id, first)
        self.assertNotEqual(storage.device_id, second)
        self.assertFalse(manager.persistent.isChecked())

    def test_changes_during_boot_validation_start_nothing(self):
        manager = self.manager
        first = self.new_device("First", self.a)
        second = self.new_device("Second", self.b)
        for change in (
            lambda: self.choose(manager.devices, second),
            lambda: self.choose(manager.device_firmware, self.b.id),
            lambda: (self.root / "a.syx").write_bytes(b"synthetic stock replaced"),
        ):
            manager.discard.click()
            self.choose(manager.devices, first)
            self.hold = threading.Event()
            self.addCleanup(self.hold.set)
            self.entered.clear()
            manager.boot.click()
            self.assertTrue(self.entered.wait(3))
            self.assertFalse(manager.boot.isEnabled())
            change()
            self.hold.set()
            self.idle()
            self.hold = None
            if manager.active is not None:  # only the file changed, after it was read
                self.finish_session()
        # The adapter receives the validated hash, so it refuses the new file.
        self.assertEqual(self.launches, [("a.syx", self.a.sha256, None)])
        self.until(lambda: manager.active is None and not manager.writes)
        manager.boot.click()
        self.idle()
        self.assertEqual(len(self.launches), 1)
        self.assertIn("changed", manager.status.text())
        self.select_package(self.a)
        self.assertIn("Current file: Modified", manager.package_report.toPlainText())

    def test_external_catalog_change_during_validation_starts_nothing(self):
        manager = self.manager
        device = self.new_device("Device", self.a)
        self.hold = threading.Event()
        self.addCleanup(self.hold.set)
        manager.boot.click()
        self.assertTrue(self.entered.wait(3))
        # Another Studio process saves while the package is being validated.
        firmware.Catalog().save_device("Device", self.b.id, device)
        self.hold.set()
        self.idle()
        self.hold = None
        self.assertEqual(self.launches, [])
        self.assertIsNone(manager.active)
        self.assertIn("changed in the catalog", manager.status.text())
        # The form now shows the saved association, and that is what boots.
        self.assertEqual(manager.device_firmware.currentData(), self.b.id)
        self.assertTrue(manager.boot.isEnabled())
        manager.boot.click()
        self.idle()
        self.finish_session()
        self.assertEqual(self.launches, [("b.syx", self.b.sha256, None)])

    def package_states(self):
        """The state each record shows, from the list and from its report."""
        states = {}
        tree = self.manager.packages
        for group in range(tree.topLevelItemCount()):
            parent = tree.topLevelItem(group)
            for row in range(parent.childCount()):
                entry = parent.child(row)
                tree.setCurrentItem(entry)
                item = self.manager._firmware(self.manager._package_id())
                report = self.manager.package_report.toPlainText()
                self.assertTrue(report.startswith(f"Current file: {entry.text(2)}"), report)
                states[item.sha256] = entry.text(2)
        return states

    def test_readding_a_changed_file_invalidates_older_records(self):
        self.assertEqual(
            self.package_states(), {self.a.sha256: "Verified", self.b.sha256: "Verified"}
        )
        new = self.add_package("a.syx", b"synthetic stock A2")
        states = {
            self.a.sha256: "Modified",
            new.sha256: "Verified",
            self.b.sha256: "Verified",  # another path is unaffected
        }
        self.assertEqual(self.package_states(), states)
        # The old record keeps its identity, and stays as history.
        old = next(item for item in self.manager.data.firmware if item.id == self.a.id)
        self.assertEqual(old, self.a)
        self.select_package(self.a)
        report = self.manager.package_report.toPlainText()
        self.assertIn(f"Package SHA-256: {self.a.sha256}", report)
        self.assertNotIn("Stock identity", report)

        # Restoring the original bytes reverses the two states.
        (self.root / "a.syx").write_bytes(b"synthetic stock A")
        self.recheck(self.a)
        states |= {self.a.sha256: "Verified", new.sha256: "Modified"}
        self.assertEqual(self.package_states(), states)

    def test_every_reading_of_a_path_updates_all_its_records(self):
        path = self.root / "a.syx"
        new = self.add_package("a.syx", b"synthetic stock A2")
        both = (self.a.sha256, new.sha256)

        def shown():
            states = self.package_states()
            self.assertEqual(states[self.b.sha256], "Verified")
            return tuple(states[digest] for digest in both)

        # A recheck of the old record recognizes the file as the new one.
        self.recheck(self.a)
        self.assertEqual(shown(), ("Modified", "Verified"))
        path.write_bytes(b"synthetic stock A3")
        self.recheck(self.a)
        self.assertEqual(shown(), ("Modified", "Modified"))

        # A managed boot also reads the file.
        self.new_device("Device", new)
        path.write_bytes(b"synthetic stock A2")
        self.manager.boot.click()
        self.idle()
        self.finish_session()
        self.assertEqual(shown(), ("Modified", "Verified"))
        path.unlink()
        self.manager.boot.click()
        self.idle()
        self.assertEqual(shown(), ("Missing", "Missing"))

        # So does an attempt to add it that fails.
        path.write_bytes(b"synthetic stock A2")
        self.recheck(new)
        self.assertEqual(shown(), ("Modified", "Verified"))
        path.unlink()
        path.mkdir()
        self.manager._add_package(str(path))
        self.idle()
        self.assertIn("regular package", self.manager.status.text())
        self.assertEqual(shown(), ("Modified", "Modified"))
        self.assertEqual(len(self.launches), 1)

    def test_failed_recheck_replaces_the_verified_report(self):
        manager = self.manager
        path = self.root / "a.syx"
        self.select_package(self.a)
        self.assertIn("Stock identity", manager.package_report.toPlainText())
        path.write_bytes(b"synthetic stock changed")
        report = self.recheck(self.a)
        self.assertIn("Current file: Modified", report)
        self.assertNotIn("Stock identity", report)
        self.assertIn("a.syx · Modified", manager.status.text())
        self.select_package(self.b)
        self.assertIn("Current file: Verified", manager.package_report.toPlainText())
        self.select_package(self.a)
        self.assertIn("Current file: Modified", manager.package_report.toPlainText())
        manager._compare_packages()
        self.assertIn("were not read", manager.package_report.toPlainText())
        self.assertIn("Current file: Modified", manager.package_report.toPlainText())
        path.unlink()
        self.assertIn("Current file: Missing", self.recheck(self.a))
        path.write_bytes(b"synthetic stock A")
        self.assertIn("Stock identity", self.recheck(self.a))
        self.assertIn("Current file: Verified", manager.package_report.toPlainText())

    def test_late_result_stays_with_its_own_package(self):
        manager = self.manager
        self.select_package(self.a)
        self.hold = threading.Event()
        self.addCleanup(self.hold.set)
        manager.recheck.click()
        self.assertIn("Validation pending", manager.package_report.toPlainText())
        self.assertNotIn("Stock identity", manager.package_report.toPlainText())
        self.assertTrue(self.entered.wait(3))
        self.select_package(self.b)
        shown = manager.package_report.toPlainText()
        (self.root / "a.syx").write_bytes(b"rejected")
        self.hold.set()
        self.idle()
        self.hold = None
        self.assertEqual(manager.package_report.toPlainText(), shown)
        self.assertIn(self.b.sha256, shown)
        self.recheck(self.a)
        self.select_package(self.b)
        self.assertEqual(manager.package_report.toPlainText(), shown)

    def test_close_during_validation_launches_nothing(self):
        self.new_device("Device", self.a)
        self.hold = threading.Event()
        self.addCleanup(self.hold.set)
        self.manager.boot.click()
        self.assertTrue(self.entered.wait(3))
        self.window.close()
        self.assertTrue(self.window.isVisible())
        self.hold.set()
        self.close_window()
        self.assertEqual(self.launches, [])
        self.assertTrue(self.manager.pool._shutdown)


@unittest.skipUnless(os.environ.get("CYCLES_P06_STOCK"), "set CYCLES_P06_STOCK for managed boot")
class FirmwareManagerStock(FirmwareManagerCase):
    def test_managed_stock_source_through_isolated_launcher(self):
        source = Path(os.environ["CYCLES_P06_STOCK"]).absolute()
        with source.open("rb") as stream:
            before = hashlib.file_digest(stream, "sha256").hexdigest()
        window = self.open_manager(EmulatorSession)
        self.add_device(source)
        self.assertEqual(self.manager.data.firmware[0].sha256, before)
        self.manager.boot.click()
        self.phase("ready", seconds=1850)
        window.stop()
        self.phase("stopped", seconds=85)
        self.assertTrue(window.view.report.workspace_removed)
        self.assertTrue(window.view.report.source_unchanged)
        self.close_window()
        self.assertEqual(
            [event.result for event in firmware.Catalog().snapshot().events],
            ["stopped", "ready", "starting"],
        )
