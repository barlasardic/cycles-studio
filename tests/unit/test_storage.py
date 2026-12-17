"""Synthetic validation of sparse, private +Drive transactions."""

import contextlib
import errno
import hashlib
import io
import json
import os
import subprocess
import sys
import tempfile
import tracemalloc
import unittest
import uuid
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from cycles_studio import storage as storage_module  # noqa: E402
from cycles_studio.drive_image import CARD_NAME  # noqa: E402
from cycles_studio.errors import StorageError  # noqa: E402
from cycles_studio.storage import DriveStore  # noqa: E402


class StorageCase(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="cycles-storage-test-")
        self.addCleanup(temporary.cleanup)
        self.base = Path(temporary.name)
        self.store = DriveStore(str(uuid.uuid4()), state_base=self.base)
        self.home = self.base / "cycles-studio" / "storage" / self.store.device_id
        self.guest = self.base / "guest"
        self.role = self.guest / "session"
        self.session = self.role / "mc-test"
        for folder in (self.guest, self.role, self.session):
            folder.mkdir(mode=0o700)
        self.card = self.session / CARD_NAME
        self.staged = self.base / "input"

    def seed(self, value):
        fd = os.open(self.card, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "wb") as image:
            image.write(b"\xbe\xef\xba\xce" + value)
            image.seek(32 * 1024 * 1024 - 1)
            image.write(b"\x01")

    def publish(self, drive, value):
        self.seed(value)
        drive.publish(self.guest, "mc-test")

    def stage_prefix(self, drive):
        drive.stage(self.staged)
        with self.staged.open("rb") as image:
            prefix = image.read(5)
        self.staged.unlink()
        return prefix[4:]

    def index(self):
        return json.loads((self.home / "index.json").read_text())

    def active_path(self):
        return self.home / f"{self.index()['active']}.img"

    def images(self):
        return {path.name: path.read_bytes() for path in self.home.glob("*.img*")}

    def damage(self, path):
        path.chmod(0o600)
        with path.open("r+b") as image:
            image.seek(4)
            image.write(b"#")
        path.chmod(0o400)


class StorageTests(StorageCase):
    def test_publish_sparse_snapshot_restore_and_reset(self):
        with self.store.lease() as drive:
            drive.stage(self.staged)
            self.assertFalse(self.staged.exists())
            self.publish(drive, b"A")
            first = drive.snapshot()
            self.assertEqual(self.stage_prefix(drive), b"A")
            self.publish(drive, b"B")
            active = drive.status()["active"]
            self.assertEqual(active["logical_bytes"], 32 * 1024 * 1024)
            self.assertLess(active["allocated_bytes"], active["logical_bytes"])
            saved = drive.restore(first)
            self.assertEqual(self.stage_prefix(drive), b"A")
            reset = drive.reset()
            self.assertIsNone(drive.status()["active"])
            abandoned_reset = drive.restore(saved)
            self.assertIn(abandoned_reset, drive.status()["snapshots"])
            self.assertEqual(self.stage_prefix(drive), b"B")
            drive.restore(reset)
            self.assertEqual(self.stage_prefix(drive), b"A")
        with self.store.lease() as drive:
            self.assertEqual(self.stage_prefix(drive), b"A")

    def test_lease_blocks_another_writer_to_same_device(self):
        with self.store.lease():
            with self.assertRaisesRegex(StorageError, "in use"), self.store.lease():
                self.fail("acquired a second lease")
            with DriveStore(str(uuid.uuid4()), state_base=self.base).lease():
                pass

    def test_rejects_checkout_storage(self):
        store = DriveStore(str(uuid.uuid4()), state_base=ROOT)
        with self.assertRaisesRegex(StorageError, "outside the checkout"), store.lease():
            self.fail("opened a store inside the repository")

    def test_rejects_guest_file_and_directory_links(self):
        with self.store.lease() as drive:
            self.publish(drive, b"A")
            self.card.unlink()
            self.card.symlink_to("/dev/null")
            with self.assertRaises(StorageError):
                drive.publish(self.guest, "mc-test")
            self.card.unlink()
            self.seed(b"B")
            self.session.rename(self.role / "real")
            self.session.symlink_to("real", target_is_directory=True)
            with self.assertRaises(StorageError):
                drive.publish(self.guest, "mc-test")
            self.assertEqual(self.stage_prefix(drive), b"A")

    def test_rejects_hardlink_and_digest_mismatch(self):
        with self.store.lease() as drive:
            self.publish(drive, b"A")
            (stored,) = self.home.glob("*.img")
            alias = self.base / "alias"
            alias.hardlink_to(stored)
            with self.assertRaises(StorageError):
                drive.snapshot()
            alias.unlink()
            stored.chmod(0o600)
            with stored.open("r+b") as image:
                image.seek(4)
                image.write(b"X")
            stored.chmod(0o400)
            with self.assertRaises(StorageError):
                drive.snapshot()

    def test_index_replacement_failure_preserves_previous_card(self):
        with self.store.lease() as drive:
            self.publish(drive, b"A")
            self.seed(b"B")
            with (
                patch("cycles_studio.storage.os.replace", side_effect=OSError),
                self.assertRaises(StorageError),
            ):
                drive.publish(self.guest, "mc-test")
            self.assertEqual(self.stage_prefix(drive), b"A")
        with self.store.lease() as drive:
            self.assertEqual(self.stage_prefix(drive), b"A")

    def test_index_missing_after_commit_does_not_start_blank(self):
        with self.store.lease() as drive:
            self.publish(drive, b"A")
        (self.home / "index.json").unlink()
        with self.assertRaises(StorageError), self.store.lease():
            self.fail("accepted a missing storage index")


class StorageRecovery(StorageCase):
    """Damage, failed writes and crashes must leave the last commit usable."""

    def test_devices_are_isolated(self):
        other = DriveStore(str(uuid.uuid4()), state_base=self.base)
        with self.store.lease() as drive, other.lease() as second:
            self.publish(drive, b"A")
            self.publish(second, b"B")
            snapshot = drive.snapshot()
            with self.assertRaisesRegex(StorageError, "unknown"):
                second.restore(snapshot)
            drive.reset()
            self.assertEqual(self.stage_prefix(second), b"B")
        self.assertEqual(other.status()["snapshots"], {})

    def test_viewing_creates_nothing(self):
        for action in (self.store.status, self.store.check):
            self.assertIsNone(action())
        for action in (self.store.snapshot, self.store.reset):
            with self.assertRaisesRegex(StorageError, "no persistent"):
                action()
        self.assertFalse((self.base / "cycles-studio").exists())

    def test_commits_keep_every_image_and_report_real_usage(self):
        with self.store.lease() as drive:
            for value in (b"A", b"B", b"C"):
                self.publish(drive, value)
            drive.snapshot("kept")
            self.publish(drive, b"D")
        self.assertEqual(len(self.images()), 4)
        status = self.store.status()
        self.assertEqual(status["unreferenced_images"], 2)
        blocks = {path: path.stat().st_blocks * 512 for path in self.home.glob("*.img")}
        self.assertEqual(status["allocated_bytes"], sum(blocks.values()))
        self.assertEqual(status["active_bytes"], blocks[self.active_path()])
        parts = ("active_bytes", "snapshot_bytes", "unreferenced_bytes", "leftover_bytes")
        self.assertEqual(sum(status[part] for part in parts), status["allocated_bytes"])

    def test_snapshot_metadata(self):
        with self.store.lease() as drive:
            self.publish(drive, b"A")
            first = drive.snapshot("  Live set ")
            for name in ("x" * 81, "two\nlines", 7, None):
                with self.subTest(name=name), self.assertRaisesRegex(StorageError, "printable"):
                    drive.snapshot(name)
            rollback = drive.restore(first)
            reset = drive.reset()
        snapshots = self.store.status()["snapshots"]
        self.assertEqual(snapshots[first]["name"], "Live set")
        self.assertEqual(
            [snapshots[key]["reason"] for key in (first, rollback, reset)],
            ["manual", "restore", "reset"],
        )
        self.assertTrue(all(entry["created"].endswith("+00:00") for entry in snapshots.values()))

    def test_version_1_store_opens_unchanged_until_the_next_commit(self):
        with self.store.lease() as drive:
            self.publish(drive, b"A")
        digest, snapshot = self.index()["active"], str(uuid.uuid4())
        index = self.home / "index.json"
        index.write_text(
            json.dumps({"version": 1, "active": digest, "snapshots": {snapshot: digest}})
        )
        before = index.read_bytes()
        entry = self.store.status()["snapshots"][snapshot]
        self.assertIsNone(entry["created"])
        with self.store.lease() as drive:
            self.assertEqual(self.stage_prefix(drive), b"A")
        self.assertEqual(index.read_bytes(), before)
        self.store.restore(snapshot)
        self.assertEqual(self.index()["version"], 2)
        self.assertIn(snapshot, self.index()["snapshots"])

    def test_invalid_index_is_refused_and_left_alone(self):
        with self.store.lease() as drive:
            self.publish(drive, b"A")
            snapshot = drive.snapshot()
        index, images = self.home / "index.json", self.images()
        good = self.index()
        entry = good["snapshots"][snapshot]
        cases = [
            b"",
            b"{",
            b"\xff\xfe",
            b"[" * 100_000,
            b"[]",
            b" " * (storage_module.META_LIMIT + 1),
        ]
        cases += [
            json.dumps(value).encode()
            for value in (
                good | {"version": 3},
                good | {"version": True},
                good | {"active": "../" + "0" * 61},
                good | {"active": 5},
                good | {"changed": "yesterday"},
                good | {"extra": 1},
                good | {"snapshots": []},
                good | {"snapshots": {"../x": entry}},
                good | {"snapshots": {snapshot: entry | {"reason": "other"}}},
                good | {"snapshots": {snapshot: entry | {"reason": []}}},
                good | {"snapshots": {snapshot: entry | {"name": "a\nb"}}},
                good | {"snapshots": {snapshot: None}},
                {"version": 1, "active": None, "snapshots": []},
                {"version": 2},
            )
        ]
        for data in cases:
            with self.subTest(data=data[:60]):
                index.write_bytes(data)
                for action in (self.store.status, self.store.snapshot, self.store.lease):
                    with self.assertRaisesRegex(StorageError, "index is missing or damaged"):
                        result = action()
                        with result:
                            self.fail("opened a damaged index")
                self.assertEqual(index.read_bytes(), data)
                self.assertEqual(self.images(), images)
        index.write_text(json.dumps(good))
        self.assertTrue(self.store.check()["ok"])

    def test_invalid_snapshot_identifiers(self):
        with self.store.lease() as drive:
            self.publish(drive, b"A")
            snapshot = drive.snapshot()
        before = self.index()
        for bad in (None, 5, "", "../index", snapshot.upper() + "x", str(uuid.uuid4())):
            with self.subTest(bad=bad), self.assertRaisesRegex(StorageError, "unknown"):
                self.store.restore(bad)
        self.assertEqual(self.index(), before)
        for bad in ("..", "", None, snapshot.replace("-", "")):
            with self.subTest(device=bad), self.assertRaises(StorageError):
                DriveStore(bad, state_base=self.base)

    def test_damaged_or_missing_active_image_does_not_block_recovery(self):
        for missing in (False, True):
            with self.subTest(missing=missing):
                self.store = DriveStore(str(uuid.uuid4()), state_base=self.base)
                self.home = self.base / "cycles-studio" / "storage" / self.store.device_id
                with self.store.lease() as drive:
                    self.publish(drive, b"A")
                    good = drive.snapshot()
                    self.publish(drive, b"B")
                path = self.active_path()
                path.rename(self.base / "gone") if missing else self.damage(path)
                expected = "missing" if missing else "damaged"
                self.assertEqual(self.store.check()["images"][path.stem], expected)
                if missing:
                    self.assertEqual(self.store.status()["active"]["problem"], "missing")
                with self.assertRaisesRegex(StorageError, "missing or damaged"):
                    self.store.snapshot()
                with self.store.lease() as drive:
                    with self.assertRaisesRegex(StorageError, "missing or damaged"):
                        drive.stage(self.base / f"refused-{expected}")
                    rollback = drive.restore(good)
                    self.assertEqual(self.stage_prefix(drive), b"A")
                    with self.assertRaisesRegex(StorageError, "missing or damaged"):
                        drive.restore(rollback)
                    self.assertEqual(self.stage_prefix(drive), b"A")
                self.assertFalse(self.store.status()["snapshots"][rollback]["verified"])
                self.assertEqual(path.exists(), not missing)

    def test_damaged_snapshot_is_never_activated(self):
        with self.store.lease() as drive:
            self.publish(drive, b"A")
            snapshot = drive.snapshot()
            self.damage(self.active_path())
            self.publish(drive, b"B")
            before = self.index()
            with self.assertRaisesRegex(StorageError, "missing or damaged"):
                drive.restore(snapshot)
            self.assertEqual(self.index(), before)
            self.assertEqual(self.stage_prefix(drive), b"B")

    def test_commit_survives_damage_to_the_same_content(self):
        with self.store.lease() as drive:
            self.publish(drive, b"A")
            path = self.active_path()
            self.damage(path)
            damaged = path.read_bytes()
            self.publish(drive, b"A")
            self.assertEqual(self.stage_prefix(drive), b"A")
        self.assertTrue(self.store.check()["ok"])
        (aside,) = self.home.glob("*.damaged-*")
        self.assertEqual(aside.read_bytes(), damaged)
        self.assertGreater(self.store.status()["leftover_bytes"], 0)

    def test_full_disk_and_denied_access_at_every_write(self):
        with self.store.lease() as drive:
            self.publish(drive, b"A")
            snapshot = drive.snapshot()
        before, images = self.index(), self.images()
        contents = iter(range(100))

        def publish(drive):
            drive.publish(self.guest, "mc-test")

        actions = {
            "publish": (publish, ("open", "pwrite", "ftruncate", "fsync", "rename", "replace")),
            "snapshot": (lambda drive: drive.snapshot(), ("open", "fsync", "replace")),
            "restore": (lambda drive: drive.restore(snapshot), ("open", "fsync", "replace")),
            "reset": (lambda drive: drive.reset(), ("open", "fsync", "replace")),
        }
        real_open = os.open
        for code, message in ((errno.ENOSPC, "disk space"), (errno.EACCES, "denied")):
            for label, (action, calls) in actions.items():
                for call in calls:
                    # New content each time. A stored image needs no second rename.
                    self.seed(b"B%d" % next(contents))

                    def fail(*args, code=code, call=call, **kwargs):
                        if call == "open" and not args[1] & os.O_CREAT:
                            return real_open(*args, **kwargs)
                        raise OSError(code, "injected")

                    with (
                        self.subTest(action=label, call=call, code=code),
                        self.store.lease() as drive,
                    ):
                        with (
                            patch.object(os, call, fail),
                            self.assertRaisesRegex(StorageError, message),
                        ):
                            action(drive)
                        self.assertEqual(self.index(), before)
                        kept = self.images()
                        self.assertEqual({name: kept[name] for name in images}, images)
                        self.assertEqual(list(self.home.glob(".pending-*")), [])
                        self.assertEqual(self.stage_prefix(drive), b"A")

    def test_unconfirmed_directory_sync_is_reported_and_state_stays_consistent(self):
        with self.store.lease() as drive:
            self.publish(drive, b"A")
            real = os.fsync

            def fail(fd):
                if fd == drive.folder:
                    raise OSError(errno.EIO, "injected")
                real(fd)

            with (
                patch.object(os, "fsync", fail),
                self.assertRaisesRegex(StorageError, "did not confirm"),
            ):
                drive.snapshot()
            self.assertEqual(len(drive.status()["snapshots"]), 1)
            drive.snapshot()
        self.assertEqual(len(self.store.status()["snapshots"]), 2)

    def test_process_killed_at_every_commit_step(self):
        """A child exits without cleanup before and after each step of a commit."""
        child = """
import os, sys
sys.path.insert(0, sys.argv[1])
from cycles_studio.storage import DriveStore
step, after = sys.argv[5], sys.argv[6] == "after"
real = getattr(os, step)
def crash(*args, **kwargs):
    if after:
        real(*args, **kwargs)
    os._exit(9)
with DriveStore(sys.argv[2], state_base=sys.argv[3]).lease() as drive:
    setattr(os, step, crash)
    drive.publish(sys.argv[4], "mc-test")
"""
        for step in ("pwrite", "ftruncate", "fsync", "rename", "replace"):
            for when in ("before", "after"):
                with self.subTest(step=step, when=when):
                    self.store = DriveStore(str(uuid.uuid4()), state_base=self.base)
                    self.home = self.base / "cycles-studio" / "storage" / self.store.device_id
                    with self.store.lease() as drive:
                        self.publish(drive, b"A")
                    images = self.images()
                    self.seed(b"B")
                    arguments = (ROOT / "src", self.store.device_id, self.base, self.guest)
                    result = subprocess.run(
                        [sys.executable, "-B", "-c", child, *map(str, arguments), step, when],
                        timeout=30,
                    )
                    self.assertEqual(result.returncode, 9)
                    committed = step == "replace" and when == "after"
                    kept = self.images()
                    self.assertEqual({name: kept[name] for name in images}, images)
                    with self.store.lease() as drive:  # the dead process holds no lock
                        self.assertEqual(self.stage_prefix(drive), b"B" if committed else b"A")
                        self.publish(drive, b"C")
                        self.assertEqual(self.stage_prefix(drive), b"C")
                    self.assertTrue(self.store.check()["ok"])

    def test_crash_before_the_first_index_does_not_lock_the_store(self):
        self.home.mkdir(parents=True, mode=0o700)
        for folder in (self.home.parent, self.home.parent.parent):
            folder.chmod(0o700)
        for name in ("lock", f".pending-{uuid.uuid4()}"):
            (self.home / name).touch(0o600)
        self.assertIsNone(self.store.status())
        with self.store.lease() as drive:
            self.publish(drive, b"A")
        self.assertEqual(len(list(self.home.glob(".pending-*"))), 1)

    def test_lock_holds_across_processes_while_reading_stays_possible(self):
        child = """
import sys
sys.path.insert(0, sys.argv[1])
from cycles_studio.storage import DriveStore
with DriveStore(sys.argv[2], state_base=sys.argv[3]).lease():
    print("held", flush=True)
    sys.stdin.read()
"""
        with self.store.lease() as drive:
            self.publish(drive, b"A")
        arguments = (ROOT / "src", self.store.device_id, self.base)
        with subprocess.Popen(
            [sys.executable, "-B", "-c", child, *map(str, arguments)],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
        ) as process:
            try:
                self.assertEqual(process.stdout.readline(), b"held\n")
                for action in (self.store.snapshot, self.store.reset):
                    with self.assertRaisesRegex(StorageError, "in use"):
                        action()
                self.assertIsNotNone(self.store.status()["active"])
                self.assertTrue(self.store.check()["ok"])
            finally:
                process.kill()
        self.store.snapshot()  # a killed owner releases the lock

    def test_links_and_shared_permissions_are_refused(self):
        with self.store.lease() as drive:
            self.publish(drive, b"A")
        index, path = self.home / "index.json", self.active_path()
        path.chmod(0o440)
        self.assertEqual(self.store.status()["active"]["problem"], "damaged")
        path.chmod(0o400)
        real = self.home / "real"
        path.rename(real)
        path.symlink_to(real)
        self.assertEqual(self.store.check()["images"][path.stem], "damaged")
        path.unlink()
        real.rename(path)
        alias = self.base / "alias"
        alias.hardlink_to(index)
        with self.assertRaisesRegex(StorageError, "index is missing or damaged"):
            self.store.status()
        alias.unlink()
        self.home.chmod(0o750)
        with self.assertRaises(StorageError):
            self.store.status()
        self.home.chmod(0o700)
        moved = self.home.with_name("moved")
        self.home.rename(moved)
        self.home.symlink_to(moved, target_is_directory=True)
        for action in (self.store.status, self.store.snapshot):
            with self.assertRaises(StorageError):
                action()

    def test_check_reports_progress_and_can_be_cancelled(self):
        with self.store.lease() as drive:
            for value in (b"A", b"B", b"C"):
                self.publish(drive, value)
        seen = []
        report = self.store.check(lambda done, total: seen.append((done, total)))
        self.assertEqual(seen, [(0, 3), (1, 3), (2, 3)])
        self.assertEqual(list(report["images"].values()), ["ok"] * 3)
        self.assertIsNone(self.store.check(cancelled=lambda: True))

    def test_snapshot_limit_leaves_room_for_session_commits(self):
        with self.store.lease() as drive:
            self.publish(drive, b"A")
            size = len(json.dumps(drive.index, separators=(",", ":")))
            with patch.object(storage_module, "META_RESERVE", storage_module.META_LIMIT - size):
                with self.assertRaisesRegex(StorageError, "limit"):
                    drive.snapshot()
                self.publish(drive, b"B")
            self.assertEqual(self.stage_prefix(drive), b"B")

    def test_large_sparse_card_uses_bounded_memory(self):
        with self.store.lease() as drive:
            self.seed(b"A")
            os.truncate(self.card, 1 << 30)
            tracemalloc.start()
            try:
                drive.publish(self.guest, "mc-test")
                drive.snapshot()
                peak = tracemalloc.get_traced_memory()[1]
            finally:
                tracemalloc.stop()
        active = self.store.status()["active"]
        self.assertEqual(active["logical_bytes"], 1 << 30)
        self.assertLess(active["allocated_bytes"], 1 << 20)
        self.assertLess(peak, 8 << 20)

    def test_command_line_only_opens_registered_devices(self):
        from cycles_studio import firmware

        def run(*arguments):
            output = io.StringIO()
            with contextlib.redirect_stdout(output), contextlib.redirect_stderr(output):
                try:
                    code = storage_module.main([self.store.device_id, *arguments])
                except SystemExit as exc:
                    code = exc.code
            return code, output.getvalue()

        with patch.dict(os.environ, {"XDG_STATE_HOME": str(self.base)}):
            with self.store.lease() as drive:
                self.publish(drive, b"A")
            self.assertIn("unknown managed", run("status")[1])
            device = firmware.Device(self.store.device_id, "Test", str(uuid.uuid4()))
            view = firmware.CatalogView(devices=(device,))
            with patch.object(firmware.Catalog, "snapshot", return_value=view):
                code, output = run("snapshot", "--name", "First")
                snapshot = json.loads(output)["snapshot_id"]
                self.assertEqual(run("reset")[0], 0)
                self.assertEqual(run("restore", snapshot)[0], 0)
                status = json.loads(run("status")[1])
                self.assertEqual(status["snapshots"][snapshot]["name"], "First")
                self.assertEqual(run("check")[0], 0)
                self.damage(self.active_path())
                self.assertEqual(run("check")[0], 1)


class StorageCapacity(StorageCase):
    """P07 review: the number of snapshots must not block undo or a save."""

    def write_index(self, index):
        (self.home / "index.json").write_text(json.dumps(index, separators=(",", ":")))

    def fill(self, room):
        """Add manual snapshots of A until ``room`` bytes are left for more."""
        with self.store.lease() as drive:
            self.publish(drive, b"A")
            drive.snapshot()
        index = self.index()
        ((key, entry),) = index["snapshots"].items()
        each = len(json.dumps({key: entry}, separators=(",", ":"))) - 1
        size = len(json.dumps(index, separators=(",", ":")))
        limit = storage_module.META_LIMIT - storage_module.META_RESERVE
        for _ in range((limit - room - size) // each):
            index["snapshots"][str(uuid.uuid4())] = entry
        self.write_index(index)
        return index["snapshots"]

    def version_1(self, count):
        with self.store.lease() as drive:
            self.publish(drive, b"A")
        digest = self.index()["active"]
        snapshots = {str(uuid.uuid4()): digest for _ in range(count)}
        self.write_index({"version": 1, "active": digest, "snapshots": snapshots})
        return snapshots

    def active(self):
        with self.store.lease(create=False) as drive:
            return self.stage_prefix(drive)

    def save(self, value):
        with self.store.lease(create=False) as drive:
            self.publish(drive, value)

    def expect_entries(self, expected):
        stored = self.store.status()["snapshots"]
        same = list(stored)[: len(expected)] == list(expected)
        self.assertTrue(same, "an old snapshot is missing or out of order")
        return stored

    def stored_index(self):
        """Compare this instead of the bytes. A failure then prints no megabyte diff."""
        return hashlib.sha256((self.home / "index.json").read_bytes()).hexdigest()

    def test_reset_at_the_limit_can_be_undone_after_another_session(self):
        old = self.fill(room=285)
        rollback = self.store.reset()
        self.save(b"B")
        undone = self.store.restore(rollback)
        self.assertEqual(self.active(), b"A")
        self.store.restore(undone)
        self.assertEqual(self.active(), b"B")
        stored = self.expect_entries(old)
        self.assertEqual(stored[rollback]["reason"], "reset")
        self.assertEqual(len(stored), len(old) + 3)
        self.assertTrue(self.store.check()["ok"])

    def test_restore_at_the_limit_can_be_undone_repeatedly(self):
        old = self.fill(room=285)
        self.save(b"B")
        target, current, other = next(iter(old)), b"B", b"A"
        for turn in range(6):
            with self.subTest(turn=turn):
                target = self.store.restore(target)
                current, other = other, current
                self.assertEqual(self.active(), current)
        self.save(b"C")
        self.store.restore(target)
        self.assertEqual(self.active(), other)
        self.expect_entries(old)

    def test_version_1_store_of_any_size_can_be_saved(self):
        for count in (6000, 6500, 9000):
            with self.subTest(count=count):
                self.store = DriveStore(str(uuid.uuid4()), state_base=self.base)
                self.home = self.base / "cycles-studio" / "storage" / self.store.device_id
                old = self.version_1(count)
                before = self.stored_index()
                size = (self.home / "index.json").stat().st_size
                self.assertLessEqual(size, storage_module.META_LIMIT)
                with self.store.lease() as drive:
                    self.assertEqual(self.stage_prefix(drive), b"A")
                    self.expect_entries(old)
                    self.assertEqual(self.stored_index(), before)
                    self.publish(drive, b"B")
                self.assertEqual(self.active(), b"B")
                stored = self.expect_entries(old)
                self.assertEqual(len(stored), count)
                self.assertEqual(
                    {entry["image"]["sha256"] for entry in stored.values()}, set(old.values())
                )
                self.assertEqual(self.store.status()["leftover_bytes"], 0)
                self.store.restore(next(iter(old)))
                self.assertEqual(self.active(), b"A")

    def test_a_save_that_cannot_fit_is_refused_before_the_session(self):
        self.version_1(3)
        before = self.stored_index()
        for code, message in (
            (errno.ENOSPC, "disk space"),
            (errno.EDQUOT, "disk space"),
            (errno.EACCES, "denied"),
        ):
            asked = []

            def full(fd, offset, size, code=code, asked=asked):
                asked.append(size)
                raise OSError(code, "injected")

            with (
                self.subTest(code=code),
                self.store.lease() as drive,
                patch.object(os, "posix_fallocate", full),
                self.assertRaisesRegex(StorageError, message),
            ):
                drive.stage(self.base / f"refused-{code}")
            image = self.active_path().stat().st_blocks * 512
            self.assertGreater(asked[0], image)
        self.assertEqual(self.stored_index(), before)
        self.assertEqual(list(self.home.glob(".pending-*")), [])
        self.assertEqual(self.active(), b"A")

    def test_no_worker_starts_when_the_save_cannot_fit(self):
        from cycles_studio import adapter, errors

        self.version_1(3)
        session = adapter.EmulatorSession(self.base / "unused.zip")
        with (
            patch.object(session, "_verify_source", return_value=b"synthetic"),
            patch.object(session, "_require_runtime"),
            patch.object(adapter.subprocess, "Popen", side_effect=AssertionError) as spawn,
            patch.object(os, "posix_fallocate", side_effect=OSError(errno.ENOSPC, "injected")),
            self.assertRaisesRegex(errors.StorageError, "disk space"),
        ):
            session.start(storage=self.store)
        spawn.assert_not_called()
        self.assertTrue(session.stop().workspace_removed)
        self.assertEqual(self.active(), b"A")

    def archived(self):
        """A store whose older snapshots have left the main index file."""
        old = self.version_1(6500)
        self.save(b"B")
        archives = sorted(self.home.glob("*.idx"))
        self.assertGreater(len(archives), 1)
        return old, archives

    def test_damaged_archive_is_refused_and_left_alone(self):
        old, archives = self.archived()
        good = {path: path.read_bytes() for path in [self.home / "index.json", *archives]}
        for path in archives:
            data = good[path]
            for bad in (None, b"", data[:-1], data.replace(b"null", b"true", 1) + b" "):
                with self.subTest(archive=path.name[:8], bad=bad and bad[-20:]):
                    path.unlink()
                    if bad is not None:
                        path.write_bytes(bad)
                        path.chmod(0o400)
                    for action in (self.store.status, self.store.reset):
                        with self.assertRaisesRegex(StorageError, "index is missing or damaged"):
                            action()
                    self.assertTrue((path.read_bytes() if path.exists() else None) == bad)
                    path.unlink(missing_ok=True)
                    path.write_bytes(data)
                    path.chmod(0o400)
        self.expect_entries(old)
        self.assertTrue({path: path.read_bytes() for path in good} == good)

    def chain(self):
        """Archive paths as the index reaches them, newest first."""
        paths, digest = [], self.index()["archive"]
        while digest is not None:
            paths.append(self.home / f"{digest}.idx")
            digest = json.loads(paths[-1].read_bytes())["previous"]
        return paths

    def long_chain(self):
        """Four archives, so that some are neither the newest nor the oldest."""
        self.archived()
        index = self.index()
        entry = next(iter(self.store.status()["snapshots"].values()))
        entry = entry | {"image": entry["image"]["sha256"]}
        each = len(json.dumps({str(uuid.uuid4()): entry}, separators=(",", ":"))) - 1
        count = (storage_module.META_LIMIT - 1024) // each  # valid, but full for a snapshot
        index["snapshots"].update({str(uuid.uuid4()): entry for _ in range(count)})
        self.write_index(index)
        self.store.snapshot()
        chain = self.chain()
        self.assertEqual(len(chain), 4)
        return list(self.store.status()["snapshots"]), chain

    @contextlib.contextmanager
    def broken(self, path, how):
        """Lose or alter one archive and put the same bytes back afterwards."""
        data = path.read_bytes()
        path.unlink()
        if how == "altered":  # same size and mode
            altered = data.replace(b"null", b"true", 1)
            self.assertTrue(len(altered) == len(data) and altered != data)
            path.write_bytes(altered)
            path.chmod(0o400)
        try:
            yield
        finally:
            path.unlink(missing_ok=True)
            path.write_bytes(data)
            path.chmod(0o400)

    def test_archive_broken_during_a_session_refuses_the_save(self):
        old, chain = self.long_chain()
        before = self.stored_index()
        for place, path in enumerate(chain):
            for how in ("missing", "altered"):
                for value in (b"B", b"C"):  # unchanged and new content
                    with (
                        self.subTest(place=place, how=how, value=value),
                        self.store.lease() as drive,
                    ):
                        self.assertEqual(self.stage_prefix(drive), b"B")
                        with (
                            self.broken(path, how),
                            self.assertRaisesRegex(StorageError, "index is missing or damaged"),
                        ):
                            self.publish(drive, value)
                        self.assertEqual(self.stored_index(), before)
                        self.assertEqual(self.stage_prefix(drive), b"B")
                    self.assertEqual(self.active(), b"B")
                    self.assertTrue(list(self.store.status()["snapshots"]) == old)
        self.save(b"C")  # the store is whole again and accepts the next save
        self.assertEqual(self.active(), b"C")
        self.assertTrue(list(self.store.status()["snapshots"]) == old)
        self.assertTrue(self.store.check()["ok"])

    def test_archive_broken_during_a_lease_refuses_every_change(self):
        old, archives = self.archived()
        before, first = self.stored_index(), next(iter(old))
        actions = {
            "snapshot": lambda drive: drive.snapshot(),
            "reset": lambda drive: drive.reset(),
            "restore": lambda drive: drive.restore(first),
        }
        for label, action in actions.items():
            for path in archives:
                with (
                    self.subTest(action=label, archive=path.name[:8]),
                    self.store.lease() as drive,
                    self.broken(path, "altered"),
                    self.assertRaisesRegex(StorageError, "index is missing or damaged"),
                ):
                    action(drive)
                self.assertEqual(self.stored_index(), before)
                self.assertEqual(self.active(), b"B")
        self.expect_entries(old)

    def test_new_archive_lost_before_its_index_is_active_refuses_the_save(self):
        old = self.version_1(6500)
        before, real = self.stored_index(), os.replace
        for lost in (1, 2):
            placed = []

            def lose(source, target, lost=lost, placed=placed, **folders):
                real(source, target, **folders)
                if target.endswith(".idx"):
                    placed.append(target)
                    if len(placed) == lost:
                        (self.home / target).unlink()

            with self.subTest(lost=lost), self.store.lease() as drive:
                with (
                    patch.object(os, "replace", lose),
                    self.assertRaisesRegex(StorageError, "index is missing or damaged"),
                ):
                    self.publish(drive, b"B")
                self.assertEqual(self.stored_index(), before)
                self.assertEqual(self.stage_prefix(drive), b"A")
        self.save(b"B")
        self.assertEqual(self.active(), b"B")
        self.expect_entries(old)

    def test_unreadable_archive_refuses_the_save_without_calling_it_damaged(self):
        _, archives = self.archived()
        before, real = self.stored_index(), os.open
        for path in archives:
            for value in (b"B", b"C"):

                def fail(name, *args, path=path, **kwargs):
                    if name == path.name:
                        raise OSError(errno.EIO, "injected")
                    return real(name, *args, **kwargs)

                with (
                    self.subTest(archive=path.name[:8], value=value),
                    self.store.lease() as drive,
                    patch.object(os, "open", fail),
                    self.assertRaisesRegex(StorageError, "could not be read or written"),
                ):
                    self.publish(drive, value)
                self.assertEqual(self.stored_index(), before)
        self.assertEqual(self.active(), b"B")

    def stop_session(self, value, broken=None):
        """End a session through the real adapter. Only the worker is replaced."""
        from types import SimpleNamespace

        from cycles_studio import adapter

        data = b"synthetic stock"
        source = self.base / "stock.syx"
        source.write_bytes(data)
        gate = SimpleNamespace(NAME=source.name, SHA=hashlib.sha256(data).hexdigest())
        session = adapter.EmulatorSession(source)
        session._digest = hashlib.sha256(data).digest()
        replies = {"boot": dict.fromkeys(adapter.Ready.__dataclass_fields__, 0)}
        replies["stop"] = {"stopped": True}
        with (
            patch.object(adapter, "stock_gate", return_value=gate),
            patch.object(session, "_verify_source", return_value=data),
            patch.object(session, "_require_runtime"),
            patch.object(session, "_wait", return_value={"mode": "stock"}),
            patch.object(session, "_call", side_effect=lambda op, *_: replies[op]),
            patch.object(session, "_halt", return_value=(0, False)),
            patch.object(adapter.subprocess, "Popen") as spawn,
        ):
            spawn.return_value.poll.return_value = None
            session.start(storage=self.store)
            self.seed(value)
            folder = session._workspace / "guest" / "session" / f"mc-{gate.SHA[:10]}"
            for path in (folder.parent.parent, folder.parent, folder):
                path.mkdir(mode=0o700, exist_ok=True)
            self.card.rename(self.base / "card")
            with (self.base / "card").open("rb") as card:
                fd = os.open(folder / CARD_NAME, os.O_WRONLY | os.O_CREAT, 0o600)
                with os.fdopen(fd, "wb") as copy:
                    copy.write(card.read())
            with self.broken(broken, "altered") if broken else contextlib.nullcontext():
                report = session.stop()
        self.assertTrue(report.graceful and report.workspace_removed)
        return session, report

    def test_adapter_reports_no_save_when_an_archive_broke(self):
        from cycles_studio.adapter import State

        old, archives = self.archived()
        before = self.stored_index()
        for path in archives:
            for value in (b"B", b"C"):
                with self.subTest(archive=path.name[:8], value=value):
                    session, report = self.stop_session(value, path)
                    self.assertIs(report.storage_committed, False)
                    self.assertIs(session.state, State.FAILED)
                    self.assertIsInstance(session.error, StorageError)
                    self.assertEqual(self.stored_index(), before)
                    self.assertEqual(self.active(), b"B")
        session, report = self.stop_session(b"C")  # the same path without damage
        self.assertIs(report.storage_committed, True)
        self.assertIs(session.state, State.STOPPED)
        self.assertEqual(self.active(), b"C")
        self.expect_entries(old)

    def test_failed_archiving_changes_nothing_and_can_be_repeated(self):
        old = self.version_1(6500)
        before = self.stored_index()
        # Two archives and the index: the writes of each kind in one commit.
        steps = {"open": 3, "fchmod": 2, "fsync": 4, "replace": 3}
        real = {call: getattr(os, call) for call in steps}
        for call, count in steps.items():
            for skip in range(count):
                seen = []

                def fail(*args, call=call, skip=skip, seen=seen, **kwargs):
                    if call != "open" or args[1] & os.O_CREAT:
                        seen.append(args)
                        if len(seen) > skip:
                            raise OSError(errno.ENOSPC, "injected")
                    return real[call](*args, **kwargs)

                with self.subTest(call=call, skip=skip), self.store.lease() as drive:
                    with (
                        patch.object(os, call, fail),
                        self.assertRaisesRegex(StorageError, "disk space"),
                    ):
                        drive.reset()
                    self.assertEqual(self.stored_index(), before)
                    self.assertEqual(self.stage_prefix(drive), b"A")
        files = len(list(self.home.glob("*.idx")))
        rollback = self.store.reset()
        # Repeated attempts write the same archives, so none of them is left over.
        self.assertEqual(len(list(self.home.glob("*.idx"))), files)
        self.assertEqual(self.store.status()["leftover_bytes"], 0)
        self.store.restore(rollback)
        self.assertEqual(self.active(), b"A")
        self.expect_entries(old)

    def test_process_killed_while_archiving(self):
        old = self.version_1(6500)
        before = self.stored_index()
        child = """
import os, sys
sys.path.insert(0, sys.argv[1])
from cycles_studio.storage import DriveStore
real, left = os.replace, int(sys.argv[4])
def crash(*args, **kwargs):
    global left
    left -= 1
    if left < 0:
        os._exit(9)
    real(*args, **kwargs)
os.replace = crash
DriveStore(sys.argv[2], state_base=sys.argv[3]).reset()
"""
        for step in range(10):
            result = subprocess.run(
                [sys.executable, "-B", "-c", child]
                + [str(ROOT / "src"), self.store.device_id, str(self.base), str(step)],
                timeout=30,
            )
            if result.returncode == 0:
                break
            with self.subTest(step=step):
                self.assertEqual(result.returncode, 9)
                self.assertEqual(self.stored_index(), before)
                self.assertEqual(self.active(), b"A")
        self.assertGreater(step, 1)
        self.assertIsNone(self.store.status()["active"])
        self.store.restore(list(self.expect_entries(old))[-1])
        self.assertEqual(self.active(), b"A")


class StorageReadErrors(StorageCase):
    """P07 review: an unreadable image is not a damaged one."""

    def digests(self):
        """Contents by name. Comparing 32 MiB images directly prints huge diffs."""
        return {name: hashlib.sha256(data).hexdigest() for name, data in self.images().items()}

    def failing(self, path, code):
        """Fail every open of one stored image, as a bad sector or a lost mount."""
        real = os.open

        def fail(name, flags, *args, **kwargs):
            if name == path.name and not flags & os.O_CREAT:
                raise OSError(code, "injected")
            return real(name, flags, *args, **kwargs)

        return patch.object(os, "open", fail)

    def test_read_error_never_moves_a_sound_image(self):
        with self.store.lease() as drive:
            self.publish(drive, b"A")
        path, before = self.active_path(), self.index()
        for code in (errno.EIO, errno.EACCES, errno.ESTALE, errno.EMFILE):
            with self.subTest(code=code):
                with (
                    self.store.lease() as drive,
                    self.failing(path, code),
                    patch.object(os, "fchmod", side_effect=OSError(errno.ENOSPC, "injected")),
                    self.assertRaises(StorageError),
                ):
                    self.publish(drive, b"A")
                self.assertEqual(self.index(), before)
                self.assertEqual([item.name for item in self.home.glob("*.img*")], [path.name])
                self.assertTrue(self.store.check()["ok"])
                with self.store.lease() as drive:
                    self.assertEqual(self.stage_prefix(drive), b"A")

    def test_read_error_while_hashing_never_moves_a_sound_image(self):
        with self.store.lease() as drive:
            self.publish(drive, b"A")
            path, inode = self.active_path(), self.active_path().stat().st_ino
            real = os.pread

            def fail(fd, *args):
                if os.fstat(fd).st_ino == inode:
                    raise OSError(errno.EIO, "injected")
                return real(fd, *args)

            with patch.object(os, "pread", fail), self.assertRaises(StorageError):
                self.publish(drive, b"A")
            self.assertEqual(path.stat().st_ino, inode)
            self.assertEqual(self.stage_prefix(drive), b"A")
        self.assertEqual(list(self.home.glob("*.damaged-*")), [])

    def test_read_error_is_not_reported_as_damage(self):
        with self.store.lease() as drive:
            self.publish(drive, b"A")
        path = self.active_path()
        with self.failing(path, errno.EIO):
            self.assertEqual(self.store.check()["images"], {path.stem: "unreadable"})
            self.assertEqual(self.store.status()["active"]["problem"], "unreadable")
            with self.assertRaisesRegex(StorageError, "could not be read or written"):
                self.store.snapshot()
            rollback = self.store.reset()  # an unreadable image must not block recovery
        self.assertFalse(self.store.status()["snapshots"][rollback]["verified"])
        self.store.restore(rollback)
        with self.store.lease() as drive:
            self.assertEqual(self.stage_prefix(drive), b"A")

    def test_failed_replacement_of_a_damaged_image_keeps_its_name(self):
        with self.store.lease() as drive:
            self.publish(drive, b"A")
            path = self.active_path()
            self.damage(path)
            damaged = self.digests()[path.name]
            for call in ("fchmod", "link", "rename"):
                with self.subTest(call=call):
                    with (
                        patch.object(os, call, side_effect=OSError(errno.ENOSPC, "injected")),
                        self.assertRaisesRegex(StorageError, "disk space"),
                    ):
                        self.publish(drive, b"A")
                    self.assertEqual(self.digests(), {path.name: damaged})
                    self.assertEqual(path.stat().st_nlink, 1)
            self.publish(drive, b"A")
            self.assertEqual(self.stage_prefix(drive), b"A")

    def test_process_killed_while_replacing_a_damaged_image(self):
        child = """
import os, sys
sys.path.insert(0, sys.argv[1])
from cycles_studio.storage import DriveStore
step, after = sys.argv[5], sys.argv[6] == "after"
real = getattr(os, step)
def crash(*args, **kwargs):
    if after:
        real(*args, **kwargs)
    os._exit(9)
with DriveStore(sys.argv[2], state_base=sys.argv[3]).lease() as drive:
    setattr(os, step, crash)
    drive.publish(sys.argv[4], "mc-test")
"""
        for step in ("fchmod", "link", "rename"):
            for when in ("before", "after"):
                with self.subTest(step=step, when=when):
                    self.store = DriveStore(str(uuid.uuid4()), state_base=self.base)
                    self.home = self.base / "cycles-studio" / "storage" / self.store.device_id
                    with self.store.lease() as drive:
                        self.publish(drive, b"A")
                    path = self.active_path()
                    self.damage(path)
                    damaged = self.digests()[path.name]
                    self.seed(b"A")
                    arguments = (ROOT / "src", self.store.device_id, self.base, self.guest)
                    result = subprocess.run(
                        [sys.executable, "-B", "-c", child, *map(str, arguments), step, when],
                        timeout=30,
                    )
                    self.assertEqual(result.returncode, 9)
                    self.assertTrue(path.exists())
                    self.assertIn(damaged, self.digests().values())
                    with self.store.lease() as drive:
                        self.publish(drive, b"A")
                        self.assertEqual(self.stage_prefix(drive), b"A")
                    self.assertIn(damaged, self.digests().values())
                    self.assertTrue(self.store.check()["ok"])
