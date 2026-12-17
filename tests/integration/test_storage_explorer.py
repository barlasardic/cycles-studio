"""Offscreen Storage Explorer tests on synthetic images in a temporary state folder."""

import errno
import hashlib
import os
import sys
import threading
import unittest
import uuid
from functools import partial
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from cycles_studio import errors, firmware  # noqa: E402
from cycles_studio.adapter import EmulatorSession, State, StopReport  # noqa: E402
from cycles_studio.drive_image import CARD_NAME  # noqa: E402
from cycles_studio.storage import DriveStore  # noqa: E402
from tests.integration.test_desktop import HAVE_QT, FakeSession  # noqa: E402
from tests.integration.test_firmware_manager import FirmwareManagerCase  # noqa: E402

if HAVE_QT:
    from PySide6.QtWidgets import QMessageBox


class DriveSession(FakeSession):
    """Holds the real lease like the adapter and commits one synthetic card."""

    publish = None
    outcome = "commit"

    def start(self, progress, cancel, *, expected_sha256=None, storage=None):
        self.lease = None
        if storage is not None:
            self.lease = storage.lease()
            self.drive = self.lease.__enter__()
        return super().start(progress, cancel)

    def stop(self):
        self._call("stop")
        self.state = State.STOPPED
        if self.lease is None:
            return StopReport(self.ms > 0, True, 0, True, True, True)
        committed = self.outcome == "commit"
        if committed:
            type(self).publish(self.drive, b"S")
        else:
            self.state = State.FAILED
            kind = errors.StorageError if self.outcome == "storage" else errors.WorkerDied
            self.error = kind("synthetic failure")
        self.lease.__exit__(None, None, None)
        self.lease = None
        return StopReport(True, committed, 0, True, True, True, committed)


class StorageExplorerTests(FirmwareManagerCase):
    def setUp(self):
        super().setUp()

        def gate(source):
            data = source.read_bytes()
            return data, hashlib.sha256(data).digest()

        patcher = patch.object(
            firmware, "stock_gate", return_value=SimpleNamespace(stock_bytes=gate)
        )
        patcher.start()
        self.addCleanup(patcher.stop)
        package = self.root / "stock.syx"
        package.write_bytes(b"synthetic stock")
        self.catalog = firmware.Catalog()
        item = self.catalog.add_firmware(str(package)).firmware_id
        self.a, self.b = (self.catalog.save_device(name, item, None) for name in ("One", "Two"))
        self.guest = self.root / "guest"
        self.session_folder = self.guest / "session" / "mc-test"
        for folder in (self.guest, self.guest / "session", self.session_folder):
            folder.mkdir(mode=0o700)
        DriveSession.publish = self.publish
        DriveSession.outcome = "commit"

    def publish(self, drive, value):
        card = self.session_folder / CARD_NAME
        card.unlink(missing_ok=True)
        with os.fdopen(os.open(card, os.O_WRONLY | os.O_CREAT, 0o600), "wb") as image:
            image.write(b"\xbe\xef\xba\xce" + value)
            image.truncate(1 << 20)
        drive.publish(self.guest, "mc-test")

    def seed(self, device_id, *values):
        store = DriveStore(device_id)
        with store.lease() as drive:
            for value in values:
                self.publish(drive, value)
        return store

    def home(self, device_id):
        return self.root / "state" / "cycles-studio" / "storage" / device_id

    def open_explorer(self, factory=FakeSession):
        self.window = self.use_window(factory)
        self.window.storage_button.click()
        self.explorer = self.window.storage_explorer
        self.idle()
        self.assertFalse(self.explorer.isModal())
        return self.explorer

    def idle(self):
        self.until(lambda: not self.explorer.jobs, seconds=10)

    def select(self, device_id):
        self.explorer.devices.setCurrentIndex(self.explorer.devices.findData(device_id))
        self.idle()

    def rows(self):
        tree = self.explorer.snapshots
        return [
            [tree.topLevelItem(row).text(column) for column in range(tree.columnCount())]
            for row in range(tree.topLevelItemCount())
        ]

    def answer(self, accept):
        box = self.explorer.dialog
        self.assertTrue(box.isVisible())
        self.assertIs(box.defaultButton(), box.button(QMessageBox.StandardButton.Cancel))
        wanted = QMessageBox.ButtonRole.DestructiveRole if accept else None
        for button in box.buttons():
            if (box.buttonRole(button) == wanted) == accept:
                button.click()
                break
        self.until(lambda: self.explorer.dialog is None)
        self.idle()

    def hold_changes(self, device_id):
        """Make snapshots of one device wait inside the storage thread."""
        entered, gate = threading.Event(), threading.Event()
        self.addCleanup(gate.set)
        real = DriveStore.snapshot

        def slow(store, name=""):
            if store.device_id == device_id:
                entered.set()
                gate.wait(10)
            return real(store, name)

        patcher = patch.object(DriveStore, "snapshot", slow)
        patcher.start()
        self.addCleanup(patcher.stop)
        return entered, gate

    def test_device_without_storage_shows_disposable_and_creates_nothing(self):
        explorer = self.open_explorer()
        self.assertEqual(explorer.device_id.text(), self.a)
        self.assertIn("Disposable", explorer.mode.text())
        for button in (explorer.create, explorer.restore, explorer.reset, explorer.check):
            self.assertFalse(button.isEnabled())
        self.assertIn("unavailable", explorer.guest.text())
        self.assertFalse(self.home(self.a).exists())

    def test_empty_catalog(self):
        with patch.object(firmware.Catalog, "snapshot", return_value=firmware.CatalogView()):
            explorer = self.open_explorer()
        self.assertIn("Firmware Manager", explorer.mode.text())
        self.assertFalse(explorer.devices.isEnabled())

    def test_snapshot_restore_and_reset(self):
        store = self.seed(self.a, b"A")
        explorer = self.open_explorer()
        self.assertIn("Persistent", explorer.mode.text())
        explorer.name.setText("Baseline")
        explorer.create.click()
        self.idle()
        self.assertIn("✓ One: Snapshot created", explorer.status.text())
        (row,) = self.rows()
        self.assertEqual((row[0], row[2], row[3]), ("Baseline", "Created by you", "1.0 MiB"))
        baseline = row[-1]
        self.assertIn(baseline, store.status()["snapshots"])
        self.assertEqual(explorer.name.text(), "")
        first = store.status()["active"]["sha256"]
        self.seed(self.a, b"B")
        explorer.reload.click()
        self.idle()

        explorer.snapshots.setCurrentItem(explorer.snapshots.topLevelItem(0))
        explorer.restore.click()
        self.assertIn(baseline, explorer.dialog.text())
        self.answer(False)
        self.assertNotEqual(store.status()["active"]["sha256"], first)
        explorer.restore.click()
        self.answer(True)
        self.assertEqual(store.status()["active"]["sha256"], first)
        self.assertIn("previous state was kept", explorer.status.text())

        explorer.reset.click()
        self.answer(False)
        self.assertIsNotNone(store.status()["active"])
        explorer.reset.click()
        self.answer(True)
        self.assertIsNone(store.status()["active"])
        self.assertIn("blank", explorer.active.text())
        self.assertEqual(
            sorted(row[2] for row in self.rows()),
            ["Before factory reset", "Before restore", "Created by you"],
        )
        self.assertFalse(explorer.reset.isEnabled())

    def test_usage_matches_the_store(self):
        store = self.seed(self.a, b"A", b"B")
        explorer = self.open_explorer()
        status = store.status()
        self.assertEqual([size for _, _, size in explorer.usage.parts][0], status["active_bytes"])
        self.assertEqual(len(explorer.usage.parts), 2)
        segments = list(explorer.usage.segments())
        self.assertAlmostEqual(segments[-1][0].right(), explorer.usage.width(), places=3)
        explorer.usage.grab()

    def test_integrity_check_names_damage_and_recovery_works(self):
        store = self.seed(self.a, b"A")
        snapshot = store.snapshot("Good")
        self.seed(self.a, b"B")
        explorer = self.open_explorer()
        self.assertIn("Not checked", explorer.active.text())
        explorer.check.click()
        self.idle()
        self.assertIn("✓ One: All 2", explorer.status.text())
        self.assertIn("✓ Verified", explorer.active.text())
        path = self.home(self.a) / f"{store.status()['active']['sha256']}.img"
        path.chmod(0o600)
        with path.open("r+b") as image:
            image.seek(5)
            image.write(b"#")
        path.chmod(0o400)
        explorer.check.click()
        self.idle()
        self.assertIn("⚠ One: 1 of 2", explorer.status.text())
        self.assertIn("Damaged", explorer.active.text())
        explorer.create.click()
        self.idle()
        self.assertIn("missing or damaged", explorer.status.text())
        explorer.snapshots.setCurrentItem(explorer.snapshots.topLevelItem(0))
        self.assertEqual(self.rows()[0][-1], snapshot)
        explorer.restore.click()
        self.answer(True)
        self.assertIn("✓", explorer.status.text())
        self.assertTrue(path.exists())

    def test_unreadable_image_is_not_called_damaged(self):
        store = self.seed(self.a, b"A")
        path = self.home(self.a) / f"{store.status()['active']['sha256']}.img"
        real = os.open

        def fail(name, flags, *args, **kwargs):
            if name == path.name:
                raise OSError(errno.EIO, "injected")
            return real(name, flags, *args, **kwargs)

        explorer = self.open_explorer()
        with patch.object(os, "open", fail):
            explorer.check.click()
            self.idle()
        self.assertIn("1 of 1 images are missing, damaged or unreadable", explorer.status.text())
        self.assertIn("⚠ Unreadable", explorer.active.text())
        explorer.check.click()
        self.idle()
        self.assertIn("✓ Verified", explorer.active.text())

    def test_damaged_index_is_explained_and_untouched(self):
        self.seed(self.a, b"A")
        index = self.home(self.a) / "index.json"
        index.write_text("{")
        explorer = self.open_explorer()
        self.assertIn("index is missing or damaged", explorer.mode.text())
        for button in (explorer.create, explorer.restore, explorer.reset, explorer.check):
            self.assertFalse(button.isEnabled())
        self.assertEqual(index.read_text(), "{")

    def test_malformed_device_id_is_reported(self):
        view = firmware.CatalogView(devices=(firmware.Device("../x", "Bad", "y"),))
        with patch.object(firmware.Catalog, "snapshot", return_value=view):
            explorer = self.open_explorer()
        self.assertIn("canonical", explorer.mode.text())
        self.assertFalse(explorer.create.isEnabled())

    def test_unexpected_errors_do_not_leak_details(self):
        explorer = self.open_explorer()
        with patch.object(DriveStore, "status", side_effect=RuntimeError("/private/path")):
            explorer.reload.click()
            self.idle()
        self.assertIn("operation failed", explorer.mode.text())
        self.assertNotIn("/private", explorer.mode.text() + explorer.status.text())

    def test_selection_change_during_a_write_keeps_results_apart(self):
        self.seed(self.a, b"A")
        self.seed(self.b, b"B")
        explorer = self.open_explorer()
        entered, gate = self.hold_changes(self.a)
        ticks = []
        explorer.create.click()
        self.until(entered.is_set)
        explorer.timer.timeout.connect(lambda: ticks.append(1))
        explorer.devices.setCurrentIndex(explorer.devices.findData(self.b))
        self.until(lambda: len(ticks) >= 3)  # the GUI keeps running
        self.assertEqual(explorer.device_id.text(), self.b)
        self.assertFalse(explorer.busy.isHidden())
        for button in (explorer.create, explorer.reset, explorer.reload):
            self.assertFalse(button.isEnabled())
        gate.set()
        self.idle()
        self.assertIn("One: Snapshot created", explorer.status.text())
        self.assertEqual(explorer.device_id.text(), self.b)
        self.assertEqual(self.rows(), [])
        self.select(self.a)
        self.assertEqual(len(self.rows()), 1)
        self.assertEqual(DriveStore(self.b).status()["snapshots"], {})

    def test_confirmation_stays_bound_to_its_device(self):
        for device in (self.a, self.b):
            self.seed(device, b"A")
        explorer = self.open_explorer()
        explorer.reset.click()
        explorer.devices.setCurrentIndex(explorer.devices.findData(self.b))
        self.answer(True)
        self.assertIsNone(DriveStore(self.a).status()["active"])
        self.assertIsNotNone(DriveStore(self.b).status()["active"])

    def test_storage_io_never_runs_on_the_gui_thread(self):
        self.seed(self.a, b"A")
        threads = set()
        real = DriveStore.view, DriveStore.lease

        def recorded(call):
            def run(store, **options):
                threads.add(threading.get_ident())
                return call(store, **options)

            return run

        with (
            patch.object(DriveStore, "view", recorded(real[0])),
            patch.object(DriveStore, "lease", recorded(real[1])),
        ):
            explorer = self.open_explorer()
            explorer.create.click()
            self.idle()
            explorer.check.click()
            self.idle()
            explorer.reset.click()
            self.answer(True)
        self.assertTrue(threads)
        self.assertNotIn(threading.get_ident(), threads)

    def boot(self, device_id, *, persistent=True):
        self.window.firmware_button.click()
        manager = self.manager = self.window.firmware_manager
        self.until(lambda: manager.job is None)
        manager.devices.setCurrentIndex(manager.devices.findData(device_id))
        manager.persistent.setChecked(persistent)
        self.until(manager.boot.isEnabled)
        manager.boot.click()
        self.until(lambda: manager.job is None)

    def phase(self, wanted):
        self.until(lambda: self.window.view.phase == wanted)

    def test_running_session_blocks_changes_and_saves(self):
        store = self.seed(self.a, b"A")
        self.seed(self.b, b"B")
        explorer = self.open_explorer(DriveSession)
        before = store.status()["active"]["sha256"]
        self.boot(self.a)
        self.phase("ready")
        self.assertEqual(self.window.storage_status.text(), "Persistent virtual +Drive")
        explorer.update_actions()
        self.assertFalse(explorer.create.isEnabled())
        self.assertFalse(explorer.reset.isEnabled())
        self.assertIn("End the session", explorer.create.toolTip())
        explorer._change(self.a, lambda target: target.reset(), "unexpected")
        self.idle()
        self.assertIn("in use", explorer.status.text())
        self.select(self.b)
        self.assertTrue(explorer.create.isEnabled())
        self.select(self.a)
        self.window.stop()
        self.phase("stopped")
        self.idle()
        self.assertEqual(self.window.status.text(), "Session ended · virtual +Drive saved")
        self.assertNotEqual(store.status()["active"]["sha256"], before)
        self.assertEqual(
            explorer.states[self.a]["active"]["sha256"], store.status()["active"]["sha256"]
        )
        self.assertTrue(explorer.create.isEnabled())

    def test_failed_sessions_keep_the_last_commit_and_say_so(self):
        store = self.seed(self.a, b"A")
        before = store.status()
        self.open_explorer(DriveSession)
        for outcome, text in (
            ("storage", "Saving the virtual +Drive could not be confirmed"),
            ("worker", "keeps its last saved state"),
        ):
            with self.subTest(outcome=outcome):
                DriveSession.outcome = outcome
                self.boot(self.a)
                self.phase("ready")
                self.window.stop()
                self.phase("failed")
                self.assertIn(text, self.window.status.text())
                self.assertEqual(store.status(), before)

    def test_boot_is_refused_while_its_storage_changes(self):
        self.seed(self.a, b"A")
        explorer = self.open_explorer(DriveSession)
        entered, gate = self.hold_changes(self.a)
        explorer.create.click()
        self.until(entered.is_set)
        self.boot(self.a)
        self.assertIn("storage operation", self.manager.status.text())
        self.assertEqual(self.window.controller.view.phase, "idle")
        gate.set()
        self.idle()
        self.boot(self.a)
        self.phase("ready")

    def test_storage_locked_elsewhere_is_explained(self):
        store = self.seed(self.a, b"A")
        self.open_explorer(DriveSession)
        with store.lease():
            self.explorer.create.click()
            self.idle()
            self.assertIn("in use", self.explorer.status.text())
            self.boot(self.a)
            self.phase("failed")
            self.assertIn("could not be opened", self.window.status.text())

    def test_boot_progress_names_the_storage_mode(self):
        progress = SimpleNamespace(step="card", overall=0.2)
        view = SimpleNamespace(phase="starting", progress=progress, report=None, error=None)
        window = self.use_window(FakeSession)
        self.assertIn("disposable", window._status(view))
        window.managed_storage = self.a
        self.assertIn("persistent", window._status(view))
        self.assertNotIn("disposable", window._status(view))

    def test_closing_waits_for_a_write_and_drops_an_open_dialog(self):
        store = self.seed(self.a, b"A")
        explorer = self.open_explorer()
        entered, gate = self.hold_changes(self.a)
        explorer.create.click()
        self.until(entered.is_set)
        self.window.close()
        self.until(lambda: self.window.controller.closed)
        self.assertTrue(self.window.isVisible())
        gate.set()
        self.close_window()
        self.assertEqual(len(store.status()["snapshots"]), 1)

    def test_closing_with_a_confirmation_changes_nothing(self):
        store = self.seed(self.a, b"A")
        self.open_explorer().reset.click()
        self.close_window()
        self.assertIsNotNone(store.status()["active"])

    def test_reopening_shows_devices_added_meanwhile(self):
        explorer = self.open_explorer()
        explorer.close()
        item = self.catalog.snapshot().firmware[0].id
        added = self.catalog.save_device("Three", item, None)
        self.assertEqual(str(uuid.UUID(added)), added)
        self.assertIs(self.window.open_storage_explorer(), explorer)
        self.idle()
        self.assertGreaterEqual(explorer.devices.findData(added), 0)
        self.assertEqual(explorer.device_id.text(), self.a)


STOCK = os.environ.get("CYCLES_STOCK")
VERIFY = os.environ.get("CYCLES_VERIFY_STORAGE") == "1"


@unittest.skipUnless(STOCK and VERIFY, "set CYCLES_STOCK and CYCLES_VERIFY_STORAGE=1")
class StockStorageExplorer(FirmwareManagerCase):
    def test_persistent_stock_session_appears_in_the_explorer(self):
        window = self.open_manager(partial(EmulatorSession, execution="bounded-idle"))
        device_id = self.add_device(Path(STOCK))
        window.storage_button.click()
        explorer = window.storage_explorer
        self.until(lambda: not explorer.jobs)
        self.assertIn("Disposable", explorer.mode.text())
        self.manager.persistent.setChecked(True)
        self.manager.boot.click()
        self.phase("ready", 180)
        self.assertTrue(window.storage_in_use(device_id))
        window.stop()
        self.phase("stopped", 60)
        self.assertIn("virtual +Drive saved", window.status.text())
        self.until(lambda: not explorer.jobs and explorer.create.isEnabled())
        explorer.create.click()
        self.until(lambda: not explorer.jobs, 20)
        explorer.check.click()
        self.until(lambda: not explorer.jobs, 20)
        self.assertIn("stored images match", explorer.status.text())
        self.assertEqual(explorer.snapshots.topLevelItemCount(), 1)
