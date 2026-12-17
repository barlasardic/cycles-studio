"""Firmware catalog checks with synthetic packages. No guest is started."""

import hashlib
import io
import os
import subprocess
import sys
import tempfile
import threading
import unittest
import zipfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from cycles_studio import adapter, errors, firmware  # noqa: E402


def synthetic_gate(source):
    """Accept only test data through the same interface as the stock gate."""
    data = source.read_bytes()
    if not data.startswith(b"synthetic stock"):
        raise ValueError("fixture is unverified")
    return data, hashlib.sha256(data).digest()


class CatalogTests(unittest.TestCase):
    def setUp(self):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.root = Path(root.name)
        self.state = self.root / "local"
        self.catalog = firmware.Catalog(self.state)
        self.source = self.root / "fixture.syx"
        self.source.write_bytes(b"synthetic stock")

    def use_gate(self):
        patcher = patch.object(
            firmware, "stock_gate", return_value=SimpleNamespace(stock_bytes=synthetic_gate)
        )
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_read_is_opt_in_and_records_only_private_metadata(self):
        self.assertEqual(self.catalog.snapshot(), firmware.CatalogView())
        self.assertFalse(self.state.exists())
        self.use_gate()
        before = self.source.read_bytes()
        self.catalog.add_firmware(self.source)
        first = self.catalog.snapshot().firmware[0]
        self.catalog.add_firmware(self.source)
        view = firmware.Catalog(self.state).snapshot()
        self.assertEqual(view.firmware, (first,))
        self.assertEqual(first.sha256, hashlib.sha256(before).hexdigest())
        self.assertEqual(self.state.stat().st_mode & 0o777, 0o700)
        files = list(self.state.iterdir())
        self.assertEqual([path.name for path in files], ["firmware.sqlite3"])
        self.assertEqual(files[0].stat().st_mode & 0o777, 0o600)
        self.assertNotIn(before, files[0].read_bytes())
        self.assertEqual(self.source.read_bytes(), before)
        self.state.chmod(0o755)
        with self.assertRaisesRegex(firmware.CatalogError, "private"):
            self.catalog.snapshot()

    def test_symlinks_special_files_and_checkout_state_are_blocked(self):
        link = self.root / "linked.syx"
        link.symlink_to(self.source)
        pipe = self.root / "pipe.syx"
        os.mkfifo(pipe)
        for invalid in (link, pipe):
            with self.subTest(invalid=invalid.name), self.assertRaises(firmware.CatalogError):
                self.catalog.add_firmware(invalid)
        self.assertFalse(self.state.exists())
        with self.assertRaisesRegex(firmware.CatalogError, "outside"):
            firmware.Catalog(adapter.ROOT / "would-be-state").add_firmware(self.source)
        with patch.dict(os.environ, {"XDG_STATE_HOME": str(self.root)}):
            self.assertEqual(firmware.state_folder(), self.root / "cycles-studio")

    def test_real_gate_rejects_filenames_and_corrupt_zip(self):
        fake = self.root / "model-cycles_OS1.13.syx"
        fake.write_bytes(b"no firmware here")
        malformed = self.root / "official.zip"
        malformed.write_bytes(b"malformed")
        for path in (fake, malformed):
            self.catalog.add_firmware(path)
        packages = self.catalog.snapshot().firmware
        self.assertEqual(len(packages), 2)
        self.assertTrue(all(not pkg.stock for pkg in packages))
        with self.assertRaisesRegex(firmware.CatalogError, "verified"):
            self.catalog.save_device("New project", packages[0].id)
        report = firmware.comparison_report(*packages)
        self.assertIn("Different packages", report)
        self.assertIn("boot blocked", report)
        self.assertNotIn(str(self.root), report)

    def test_device_ids_survive_catalog_reopen_and_package_switch(self):
        self.use_gate()
        copy = self.root / "copy.syx"
        copy.write_bytes(self.source.read_bytes())
        self.catalog.add_firmware(self.source)
        self.catalog.add_firmware(copy)
        a, b = self.catalog.snapshot().firmware
        report = firmware.comparison_report(a, b)
        self.assertIn("Identical package bytes", report)
        self.assertIn("same recognized stock OS", report)
        first = self.catalog.save_device("First", a.id)
        second = self.catalog.save_device("Second", a.id)
        self.assertNotEqual(first, second)
        reopened = firmware.Catalog(self.state)
        with self.assertRaisesRegex(firmware.CatalogError, "devices using"):
            reopened.remove_firmware(a.id)
        self.assertEqual(reopened.save_device("Renamed", b.id, first), first)
        launch = reopened.prepare_launch(first)
        self.assertEqual((launch.device_id, launch.path, launch.sha256), (first, b.path, b.sha256))
        reopened.record_boot(launch, "failed", error=str(self.root / "stray.log"))
        event = reopened.snapshot().events[0]
        self.assertEqual(
            (event.device_id, event.sha256, event.error), (first, b.sha256, "session_error")
        )
        self.assertNotIn(str(self.root), repr(event))

    def test_changed_stock_package_remains_bound_to_previous_identity(self):
        self.use_gate()
        self.catalog.add_firmware(self.source)
        old = self.catalog.snapshot().firmware[0]
        device = self.catalog.save_device("Bound device", old.id)
        self.source.write_bytes(b"synthetic stock replacement")
        with self.assertRaisesRegex(firmware.CatalogError, "changed"):
            self.catalog.prepare_launch(device)
        event = self.catalog.snapshot().events[0]
        self.assertEqual((event.result, event.sha256), ("validation_failed", old.sha256))
        self.catalog.add_firmware(self.source)
        self.assertEqual(len(self.catalog.snapshot().firmware), 2)
        with self.assertRaises(firmware.CatalogError):
            self.catalog.prepare_launch(device)

    def test_check_names_the_state_of_the_current_file(self):
        self.use_gate()
        original = self.source.read_bytes()
        added = self.catalog.add_firmware(self.source)
        item = self.catalog.snapshot().firmware[0]
        self.assertEqual((added.firmware_id, added.state), (item.id, firmware.VERIFIED))

        other = self.root / "other.syx"
        other.write_bytes(original)

        def unreadable():
            self.source.write_bytes(original)
            self.source.chmod(0)

        cases = [
            (firmware.MODIFIED, lambda: self.source.write_bytes(b"synthetic stock 2")),
            (firmware.MODIFIED, lambda: self.source.write_bytes(b"not accepted")),
            (firmware.MODIFIED, lambda: self.source.symlink_to(other)),
            (firmware.MODIFIED, self.source.mkdir),
            (firmware.MISSING, lambda: None),
        ]
        if os.geteuid():  # root can read every file
            cases.append((firmware.UNREADABLE, unreadable))
        for state, replace in cases:
            with self.subTest(state=state):
                if self.source.is_dir() and not self.source.is_symlink():
                    self.source.rmdir()
                else:
                    self.source.unlink(missing_ok=True)
                replace()
                check = self.catalog.check(item)
                self.assertEqual(check.state, state)
                report = firmware.validation_report(item, check)
                self.assertNotIn("Stock identity", report)
                self.assertNotIn("matched its cataloged", report)
                self.assertIn("It does not verify the current file", report)
        self.source.unlink(missing_ok=True)
        self.source.write_bytes(original)
        check = self.catalog.check(item)
        self.assertEqual((check.state, check.message), (firmware.VERIFIED, ""))
        report = firmware.validation_report(item, check)
        self.assertIn("Stock identity: Model:Cycles OS 1.13", report)
        with patch.object(self.catalog, "validate", side_effect=RuntimeError("private detail")):
            check = self.catalog.check(item)
        self.assertEqual(check.state, firmware.FAILED)
        self.assertNotIn("private detail", firmware.validation_report(item, check))

    def test_comparison_separates_records_from_current_files(self):
        self.use_gate()
        self.catalog.add_firmware(self.source)
        item = self.catalog.snapshot().firmware[0]
        self.assertIn("were not read", firmware.comparison_report(item, item))
        self.assertEqual(
            firmware.comparison_report(item, item).count("Current file: Not checked"), 2
        )
        self.source.write_bytes(b"changed")
        report = firmware.comparison_report(item, item, None, self.catalog.check(item))
        self.assertIn("Current file: Not checked", report)
        self.assertIn("Current file: Modified", report)
        self.assertNotIn("Stock identity", report)

    def test_package_swapped_before_the_gate_is_not_misclassified(self):
        def swap(source):
            source.write_bytes(b"not accepted")
            return synthetic_gate(source)

        gate = SimpleNamespace(stock_bytes=swap)
        with (
            patch.object(firmware, "stock_gate", return_value=gate),
            self.assertRaisesRegex(firmware.CatalogError, "changed during validation"),
        ):
            self.catalog.add_firmware(self.source)
        self.assertEqual(self.catalog.snapshot().firmware, ())

    def test_damaged_zip_payloads_stay_unverified(self):
        from scripts.stock import NAME, SIZE

        package = self.root / "damaged.zip"
        for method in (zipfile.ZIP_DEFLATED, zipfile.ZIP_BZIP2, zipfile.ZIP_LZMA):
            with self.subTest(method=method):
                buffer = io.BytesIO()
                with zipfile.ZipFile(buffer, "w", method) as archive:
                    archive.writestr(NAME, bytes(range(251)) * (SIZE // 251) + bytes(SIZE % 251))
                data = bytearray(buffer.getvalue())
                start = 30 + len(NAME) + 9
                data[start : start + 60] = b"\xff" * 60
                package.write_bytes(data)
                self.assertFalse(firmware.inspect_package(package).stock)

    def test_interrupted_write_is_rolled_back_by_a_reader(self):
        self.use_gate()
        self.catalog.add_firmware(self.source)
        before = self.catalog.snapshot()
        script = """
import os, sqlite3, sys
db = sqlite3.connect(sys.argv[1], isolation_level=None)
db.execute("PRAGMA cache_size = 1")
db.execute("BEGIN IMMEDIATE")
for i in range(3000):
    db.execute("INSERT INTO boot VALUES (?, ?, 'd', 's', 'ready', NULL)", (i, "t" * 200))
os._exit(9)
"""
        path = self.state / "firmware.sqlite3"
        result = subprocess.run([sys.executable, "-c", script, str(path)], timeout=30)
        self.assertEqual(result.returncode, 9)
        self.assertTrue((self.state / "firmware.sqlite3-journal").exists())
        self.assertEqual(firmware.Catalog(self.state).snapshot(), before)

    def test_concurrent_catalogs_keep_every_write(self):
        self.use_gate()
        self.catalog.add_firmware(self.source)
        item = self.catalog.snapshot().firmware[0]
        failures = []

        def work(number):
            try:
                catalog = firmware.Catalog(self.state)
                for index in range(5):
                    catalog.add_firmware(self.source)
                    catalog.save_device(f"Device {number} {index}", item.id)
            except Exception as exc:
                failures.append(exc)

        threads = [threading.Thread(target=work, args=(number,)) for number in range(4)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(30)
        self.assertEqual(failures, [])
        view = self.catalog.snapshot()
        self.assertEqual(view.firmware, (item,))
        self.assertEqual(len({device.id for device in view.devices}), 20)

    def test_launch_is_bound_to_the_package_the_user_was_shown(self):
        self.use_gate()
        other = self.root / "other.syx"
        other.write_bytes(b"synthetic stock B")
        a = self.catalog.add_firmware(self.source).firmware_id
        b = self.catalog.add_firmware(other).firmware_id
        device = self.catalog.save_device("Device", a)
        self.assertEqual(self.catalog.prepare_launch(device, a).path, str(self.source))
        firmware.Catalog(self.state).save_device("Device", b, device)
        with self.assertRaisesRegex(firmware.CatalogError, "changed in the catalog"):
            self.catalog.prepare_launch(device, a)
        self.assertEqual(self.catalog.snapshot().events, ())

    def test_catalog_change_during_validation_blocks_the_launch(self):
        self.use_gate()
        other = self.root / "other.syx"
        other.write_bytes(b"synthetic stock B")
        self.catalog.add_firmware(self.source)
        self.catalog.add_firmware(other)
        a, b = (
            next(item.id for item in self.catalog.snapshot().firmware if item.path == str(path))
            for path in (self.source, other)
        )
        device = self.catalog.save_device("Device", a)
        writer = firmware.Catalog(self.state)  # another Studio process

        def unverify(stock):
            with writer._db(write=True) as db:
                db.execute("UPDATE firmware SET stock = ? WHERE id = ?", (stock, a))

        def remove():
            with writer._db(write=True) as db:
                db.execute("DELETE FROM device WHERE id = ?", (device,))

        validate = self.catalog.validate
        for name, change, undo in (
            (
                "package",
                lambda: writer.save_device("Device", b, device),
                lambda: writer.save_device("Device", a, device),
            ),
            (
                "name",
                lambda: writer.save_device("Renamed", a, device),
                lambda: writer.save_device("Device", a, device),
            ),
            ("record", lambda: unverify(0), lambda: unverify(1)),
            ("removed", remove, lambda: None),
        ):
            with self.subTest(change=name):

                def validate_then_change(item, change=change):
                    current = validate(item)
                    change()
                    return current

                try:
                    with (
                        patch.object(self.catalog, "validate", validate_then_change),
                        self.assertRaisesRegex(firmware.CatalogError, "catalog"),
                    ):
                        self.catalog.prepare_launch(device, a)
                finally:
                    undo()
        self.assertEqual(self.catalog.snapshot().events, ())

    def test_adapter_rejects_another_valid_package_before_spawning(self):
        expected_sha256 = hashlib.sha256(self.source.read_bytes()).hexdigest()
        self.source.write_bytes(b"synthetic stock changed after the desktop recheck")
        session = adapter.EmulatorSession(self.source)
        gate = SimpleNamespace(stock_bytes=synthetic_gate)
        with (
            patch.object(adapter, "stock_gate", return_value=gate),
            patch.object(session, "_require_runtime") as runtime,
            patch.object(session, "_spawn") as spawn,
            self.assertRaises(errors.IntegrityError),
        ):
            session.start(expected_sha256=expected_sha256)
        runtime.assert_not_called()
        spawn.assert_not_called()
        self.assertEqual(session.state, adapter.State.FAILED)
