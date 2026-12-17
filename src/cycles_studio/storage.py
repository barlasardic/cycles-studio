"""Private card storage for one managed virtual device.

Images are content addressed and never deleted or changed here. The index is
the only mutable file. It is replaced atomically, so a reader without the lock
sees one complete state and a failed write leaves the previous one.

The index file has a size limit, the history does not. Entries that no longer
fit move to archives: unchangeable files named by SHA-256, each naming the one
before it. The index names the newest, so all of them are part of one commit.
"""

import argparse
import errno
import fcntl
import hashlib
import json
import os
import re
import stat
import uuid
from contextlib import ExitStack, contextmanager, nullcontext
from datetime import UTC, datetime
from pathlib import Path

from .drive_image import CARD_NAME, ImageChanged, image_stat, stream_card
from .errors import StorageError

DIGEST = re.compile(r"[0-9a-f]{64}")
META = "index.json"
META_LIMIT = 1024 * 1024
META_RESERVE = 4096  # kept free of snapshots, so that a session commit rarely archives
ARCHIVE_FRAME = 256  # more than an archive needs around its entries
NAME_LIMIT = 80
REASONS = ("manual", "reset", "restore")
PENDING = ".pending-"
NO_STORAGE = "the virtual device has no persistent +Drive yet"
CHECKOUT = Path(__file__).resolve().parents[2]
DIRECTORY = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
FILE = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK


class _ImageProblem(ValueError):
    """A stored image is missing, unsafe or does not match its name."""


class _IndexProblem(ValueError):
    """The index is missing beside stored data, unreadable or malformed."""


def _now():
    return datetime.now(UTC).isoformat(timespec="seconds")


def _time(value):
    if not isinstance(value, str):
        return False
    try:
        return datetime.fromisoformat(value).utcoffset() is not None
    except ValueError:
        return False


def _label(value):
    return (
        isinstance(value, str) and len(value) <= NAME_LIMIT and (not value or value.isprintable())
    )


def _digest(value):
    return value is None or isinstance(value, str) and DIGEST.fullmatch(value) is not None


def _uuid(value):
    try:
        return str(uuid.UUID(value)) == value
    except (AttributeError, TypeError, ValueError):
        return False


@contextmanager
def _fd(name, flags, mode=0o600, *, directory=None):
    fd = os.open(name, flags, mode, dir_fd=directory)
    try:
        yield fd
    finally:
        os.close(fd)


def _private(fd, *, folder=False):
    info = os.fstat(fd)
    correct_type = stat.S_ISDIR(info.st_mode) if folder else stat.S_ISREG(info.st_mode)
    if not (
        correct_type
        and info.st_uid == os.geteuid()
        and not info.st_mode & 0o077
        and (folder or info.st_nlink == 1)
    ):
        raise ValueError("unexpected private storage entry")
    return info


@contextmanager
def _directory(parent, name, *, create=False):
    if create:
        try:
            os.mkdir(name, 0o700, dir_fd=parent)
        except FileExistsError:
            pass
        else:
            os.fsync(parent)
    with _fd(name, DIRECTORY, directory=parent) as directory:
        _private(directory, folder=True)
        yield directory


@contextmanager
def _storage_errors():
    try:
        yield
    except _ImageProblem as exc:
        raise StorageError(
            "a +Drive image is missing or damaged. Stored data was left as it is"
        ) from exc
    except _IndexProblem as exc:
        raise StorageError(
            "the +Drive index is missing or damaged. Stored data was left as it is"
        ) from exc
    except (OSError, ValueError, RecursionError) as exc:
        code = getattr(exc, "errno", None)
        if code in (errno.ENOSPC, errno.EDQUOT):
            message = "there is not enough disk space. The last saved +Drive is unchanged"
        elif code in (errno.EACCES, errno.EPERM, errno.EROFS):
            message = "access to the private +Drive was denied"
        elif isinstance(exc, OSError):
            message = "the private +Drive could not be read or written. Stored data is unchanged"
        else:
            message = "could not verify or update the private +Drive"
        raise StorageError(message) from exc


def _state_base():
    state = os.environ.get("XDG_STATE_HOME")
    return Path(state) if state and Path(state).is_absolute() else Path.home() / ".local/state"


class DriveStore:
    """Address one virtual device's local store by its stable UUID."""

    def __init__(self, device_id, *, state_base=None):
        if not _uuid(device_id):
            raise StorageError("storage needs a canonical managed device UUID")
        self.device_id = device_id
        self.state_base = Path(state_base) if state_base is not None else _state_base()

    @classmethod
    def for_device(cls, device_id):
        return cls(device_id)

    def _check_base(self):
        if (self.state_base / "cycles-studio").resolve().is_relative_to(CHECKOUT):
            raise StorageError("choose private state storage outside the checkout")

    def _folder(self, stack, *, create):
        base = stack.enter_context(_fd(self.state_base, DIRECTORY))
        studio = stack.enter_context(_directory(base, "cycles-studio", create=create))
        drives = stack.enter_context(_directory(studio, "storage", create=create))
        return stack.enter_context(_directory(drives, self.device_id, create=create))

    @contextmanager
    def view(self):
        """Yield a read-only view, or None when the device has no storage yet.

        This takes no lock and creates nothing, so it also works beside a
        running session. It then shows the last committed state.
        """
        with ExitStack() as stack:
            with _storage_errors():
                self._check_base()
                try:
                    view = _DriveView(self._folder(stack, create=False))
                except FileNotFoundError:
                    view = None
                if view is not None and not view.load():
                    view = None
            yield view

    @contextmanager
    def lease(self, *, create=True):
        """Yield the only writer. Without ``create`` the storage must exist."""
        with ExitStack() as stack:
            with _storage_errors():
                self._check_base()
                flags = os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK
                if create:
                    self.state_base.mkdir(mode=0o700, parents=True, exist_ok=True)
                    flags |= os.O_CREAT
                try:
                    folder = self._folder(stack, create=create)
                    lock = stack.enter_context(_fd("lock", flags, directory=folder))
                except FileNotFoundError:
                    if create:
                        raise
                    raise StorageError(NO_STORAGE) from None
                _private(lock)
                try:
                    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    raise StorageError("the virtual device's +Drive is in use") from None
                drive = _DriveLease(folder)
                if not drive.load():
                    if not create:
                        raise StorageError(NO_STORAGE)
                    drive.initialize()
            yield drive

    # One call per request, for the desktop and the command line.
    def status(self):
        with self.view() as view:
            return None if view is None else view.status()

    def check(self, progress=None, cancelled=None):
        with self.view() as view:
            return None if view is None else view.check(progress, cancelled)

    def snapshot(self, name=""):
        with self.lease(create=False) as drive:
            return drive.snapshot(name)

    def reset(self):
        with self.lease(create=False) as drive:
            return drive.reset()

    def restore(self, snapshot):
        with self.lease(create=False) as drive:
            return drive.restore(snapshot)


def _json(value):
    return json.dumps(value, separators=(",", ":")).encode("ascii")


def _current_index(stored):
    """Validate a stored index. -> (its version 2 form, its newest archive or None)."""
    if not isinstance(stored, dict) or type(stored.get("version")) is not int:
        raise ValueError("invalid storage index")
    index, archive = stored, None
    if stored["version"] == 3 and stored.get("archive") is not None:
        # Version 2 and the archive that holds the older snapshots.
        index = dict(stored, version=2)
        archive = index.pop("archive")
    if stored["version"] == 1 and set(stored) == {"version", "active", "snapshots"}:
        # P02 stores had no times or names. Every snapshot had been verified.
        if not isinstance(stored["snapshots"], dict):
            raise ValueError("invalid storage index")
        index = {
            "version": 2,
            "active": stored["active"],
            "changed": None,
            "snapshots": {
                key: _entry(image, None, "", None, True)
                for key, image in stored["snapshots"].items()
            },
        }
    if (
        index["version"] != 2
        or set(index) != {"version", "active", "changed", "snapshots"}
        or not _digest(index["active"])
        or not (index["changed"] is None or _time(index["changed"]))
        or not _digest(archive)
        or not _valid_snapshots(index["snapshots"])
    ):
        raise ValueError("invalid storage index")
    return index, archive


def _entry(image, created, name, reason, verified):
    return {
        "image": image,
        "created": created,
        "name": name,
        "reason": reason,
        "verified": verified,
    }


def _valid_snapshots(snapshots):
    return (
        isinstance(snapshots, dict)
        and all(_uuid(key) for key in snapshots)
        and all(_valid_entry(entry) for entry in snapshots.values())
    )


def _parts(snapshots):
    """Split snapshots, in order, into parts that each fit one archive."""
    part, size = {}, ARCHIVE_FRAME
    for key, entry in snapshots.items():
        length = len(_json({key: entry}))
        if part and size + length > META_LIMIT:
            yield part
            part, size = {}, ARCHIVE_FRAME
        part[key] = entry
        size += length
    if part:
        yield part


def _valid_entry(entry):
    return (
        isinstance(entry, dict)
        and set(entry) == {"image", "created", "name", "reason", "verified"}
        and _digest(entry["image"])
        and (entry["created"] is None or _time(entry["created"]))
        and _label(entry["name"])
        and (entry["reason"] is None or entry["reason"] in REASONS)
        and type(entry["verified"]) is bool
    )


class _DriveView:
    """The last committed state. Nothing here writes."""

    def __init__(self, folder):
        self.folder = folder
        self.index = None  # version 2 form with the snapshots of every archive
        self._stored = None  # exactly what the index file held
        self._archive = None  # the newest archive
        self._archives = set()  # all of them
        self._archived = set()  # the snapshots in them

    def _read_meta(self, name):
        with _fd(name, FILE, directory=self.folder) as source:
            info = _private(source)
            if info.st_size > META_LIMIT:
                raise ValueError("storage index is too large")
            with os.fdopen(os.dup(source), "rb") as reader:
                return reader.read(META_LIMIT + 1)

    def _read_index(self):
        return json.loads(self._read_meta(META))

    def _read_archives(self, digest):
        """Verify the chain from the newest archive. -> {digest: snapshots}, oldest first."""
        parts = {}
        while digest is not None:
            data = self._read_meta(self._archive_name(digest))
            if hashlib.sha256(data).hexdigest() != digest:
                raise ValueError("an index archive does not match its name")
            archive = json.loads(data)
            if (
                not isinstance(archive, dict)
                or set(archive) != {"previous", "snapshots"}
                or not _digest(archive["previous"])
                or not _valid_snapshots(archive["snapshots"])
            ):
                raise ValueError("invalid index archive")
            parts[digest] = archive["snapshots"]
            digest = archive["previous"]
        return dict(reversed(parts.items()))

    def load(self):
        """Return False for a store that never held anything."""
        try:
            self._stored = self._read_index()
        except FileNotFoundError:
            # The index precedes the first image, so a crash before it can
            # leave only the lock and temporary files.
            names = set(os.listdir(self.folder)) - {"lock"}
            if not all(name.startswith(PENDING) for name in names):
                raise _IndexProblem("storage index is missing") from None
            return False
        except (ValueError, RecursionError) as exc:
            raise _IndexProblem("storage index is invalid") from exc
        try:
            index, self._archive = _current_index(self._stored)
            archives = self._read_archives(self._archive)
            parts = [*archives.values(), index["snapshots"]]
            snapshots = {key: entry for part in parts for key, entry in part.items()}
            if len(snapshots) != sum(map(len, parts)):
                raise ValueError("a snapshot is stored twice")
        except (FileNotFoundError, ValueError, RecursionError) as exc:
            raise _IndexProblem("storage index is invalid or incomplete") from exc
        self.index = dict(index, snapshots=snapshots)
        self._archives = set(archives)
        self._archived = snapshots.keys() - index["snapshots"].keys()
        return True

    @staticmethod
    def _name(digest):
        return f"{digest}.img"

    @staticmethod
    def _archive_name(digest):
        return f"{digest}.idx"

    def _read_card(self, digest, destination=None):
        """Read one image in full. Only proven damage raises ``_ImageProblem``.

        A read error says nothing about the stored bytes and stays an OSError.
        """
        try:
            with _fd(self._name(digest), FILE, directory=self.folder) as source:
                if stat.S_IMODE(os.fstat(source).st_mode) != 0o400:
                    raise ValueError("storage image is not read-only")
                if stream_card(source, destination) != digest:
                    raise ValueError("the private +Drive digest does not match")
        except ImageChanged:
            raise
        except (OSError, ValueError) as exc:
            # ELOOP: a link stands in place of the image.
            if isinstance(exc, OSError) and exc.errno not in (errno.ENOENT, errno.ELOOP):
                raise
            raise _ImageProblem(str(exc)) from exc

    def _examine(self, digest):
        """Hash one image: "ok", "missing" or "damaged". Read errors are raised."""
        try:
            self._read_card(digest)
        except _ImageProblem as exc:
            return "missing" if isinstance(exc.__cause__, FileNotFoundError) else "damaged"
        return "ok"

    def _verify(self, digest):
        """Like ``_examine``, but a failed reading is the state "unreadable"."""
        try:
            return self._examine(digest)
        except (OSError, ImageChanged):
            return "unreadable"

    def _images(self):
        """Every stored or referenced image, and the names of all other files."""
        names = set(os.listdir(self.folder)) - {"lock", META}
        stored = {
            name[:-4] for name in names if name.endswith(".img") and DIGEST.fullmatch(name[:-4])
        }
        entries = self.index["snapshots"].values()
        saved = {entry["image"] for entry in entries} - {None}
        active = {self.index["active"]} - {None}
        others = names - {self._name(digest) for digest in stored}
        return active, saved, stored, others - set(map(self._archive_name, self._archives))

    def _measure(self, digest):
        usage = {"sha256": digest, "logical_bytes": 0, "allocated_bytes": 0, "problem": None}
        try:
            with _fd(self._name(digest), FILE, directory=self.folder) as image:
                info = os.fstat(image)
                usage["logical_bytes"] = info.st_size
                usage["allocated_bytes"] = info.st_blocks * 512
                image_stat(image)
                if stat.S_IMODE(info.st_mode) != 0o400:
                    usage["problem"] = "damaged"
        except FileNotFoundError:
            usage["problem"] = "missing"
        except ValueError:
            usage["problem"] = "damaged"
        except OSError as exc:
            usage["problem"] = "damaged" if exc.errno == errno.ELOOP else "unreadable"
        return usage

    def status(self):
        """Sizes and metadata. Contents are only verified by ``check``."""
        with _storage_errors():
            active, saved, stored, others = self._images()
            usage = {digest: self._measure(digest) for digest in active | saved | stored}

            def allocated(digests):
                return sum(usage[digest]["allocated_bytes"] for digest in digests)

            leftover = 0
            for name in others:
                try:
                    info = os.stat(name, dir_fd=self.folder, follow_symlinks=False)
                except FileNotFoundError:
                    continue  # a writer finished with its temporary file
                leftover += info.st_blocks * 512
            return {
                "active": usage.get(self.index["active"]),
                "changed": self.index["changed"],
                "snapshots": {
                    key: dict(entry, image=usage.get(entry["image"]))
                    for key, entry in self.index["snapshots"].items()
                },
                "allocated_bytes": allocated(usage) + leftover,
                "active_bytes": allocated(active),
                "snapshot_bytes": allocated(saved - active),
                "unreferenced_bytes": allocated(stored - active - saved),
                "unreferenced_images": len(stored - active - saved),
                "leftover_bytes": leftover,
            }

    def check(self, progress=None, cancelled=None):
        """Hash every image, including unreferenced ones. Change nothing.

        Returns the state of each digest, or None when cancelled.
        """
        with _storage_errors():
            active, saved, stored, _ = self._images()
            digests = sorted(active | saved | stored)
            images = {}
            for done, digest in enumerate(digests):
                if cancelled is not None and cancelled():
                    return None
                if progress is not None:
                    progress(done, len(digests))
                images[digest] = self._verify(digest)
            return {"ok": all(state == "ok" for state in images.values()), "images": images}


class _DriveLease(_DriveView):
    """The single writer of one device's store."""

    def initialize(self):
        self._write_index({"version": 2, "active": None, "changed": None, "snapshots": {}})

    @contextmanager
    def _pending(self):
        name = f"{PENDING}{uuid.uuid4()}"
        flags = os.O_RDWR | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
        try:
            with _fd(name, flags, directory=self.folder) as fd:
                yield name, fd
        finally:
            try:
                os.unlink(name, dir_fd=self.folder)
            except FileNotFoundError:
                pass

    def _encode(self, index, limit=META_LIMIT):
        """-> (index file content, its bytes, new archives as (digest, bytes)).

        Committed entries are archived once they no longer fit. A new entry
        stays in the index, so a repeated attempt writes the same archives.
        """
        recent = {
            key: entry for key, entry in index["snapshots"].items() if key not in self._archived
        }

        def head(snapshots, archive):
            content = dict(index, snapshots=snapshots)
            return content if archive is None else dict(content, version=3, archive=archive)

        stored, archives = head(recent, self._archive), []
        data = _json(stored)
        if len(data) > limit:
            committed = {} if self.index is None else self.index["snapshots"]
            newest = self._archive
            for part in _parts({key: recent[key] for key in recent if key in committed}):
                body = _json({"previous": newest, "snapshots": part})
                newest = hashlib.sha256(body).hexdigest()
                archives.append((newest, body))
            added = {key: entry for key, entry in recent.items() if key not in committed}
            stored = head(added, newest)
            data = _json(stored)
        if len(data) > limit or any(len(body) > META_LIMIT for _, body in archives):
            raise StorageError("the virtual device has reached its snapshot index limit")
        return stored, data, archives

    @contextmanager
    def _written(self, data):
        """Yield the name of a complete, flushed temporary file."""
        with self._pending() as (name, fd):
            with os.fdopen(os.dup(fd), "wb") as writer:
                writer.write(data)
            os.fsync(fd)
            yield name, fd

    def _write_index(self, index, *, limit=META_LIMIT):
        stored, data, archives = self._encode(index, limit)
        # Until the index names them, new archives are unused files.
        for digest, body in archives:
            with self._written(body) as (name, fd):
                os.fchmod(fd, 0o400)
                target = self._archive_name(digest)
                os.replace(name, target, src_dir_fd=self.folder, dst_dir_fd=self.folder)
        if archives:
            os.fsync(self.folder)
        with self._written(data) as (name, _):
            self._confirm(stored.get("archive"))
            os.replace(name, META, src_dir_fd=self.folder, dst_dir_fd=self.folder)
        self.index, self._stored = index, stored
        self._archive = stored.get("archive")
        self._archives.update(digest for digest, _ in archives)
        self._archived = index["snapshots"].keys() - stored["snapshots"].keys()
        try:
            os.fsync(self.folder)
        except OSError as exc:
            raise StorageError(
                "the +Drive was updated, but the disk did not confirm the change"
            ) from exc

    def _confirm(self, archive):
        """Check the stored index, and every archive from ``archive`` back, again.

        The lease keeps other writers out, but not damage since it was opened.
        Success must never be reported for an index that could not be opened.
        """
        try:
            stored = None if self._stored is None else self._read_index()
            self._read_archives(archive)
        except (FileNotFoundError, ValueError, RecursionError) as exc:
            raise _IndexProblem("the stored index is no longer valid") from exc
        if stored != self._stored:
            raise ValueError("storage index changed during the lease")

    def _require_room(self):
        """Fail now if a save of about the present size could not succeed."""
        active = self.index["active"]
        _, data, archives = self._encode(dict(self.index, active="0" * 64, changed=_now()))
        size = len(data) + sum(len(body) for _, body in archives)
        if active is not None:
            size += os.stat(self._name(active), dir_fd=self.folder).st_blocks * 512
        with self._pending() as (_, fd):  # also proves that the folder is writable
            os.posix_fallocate(fd, 0, size)

    def stage(self, target):
        """Copy the active image into the worker's read-only input tree.

        This starts a session that will want to save, so it is refused when
        the store has no room for that. Nothing is reserved for later.
        """
        with _storage_errors():
            active = self.index["active"]
            if active is not None:
                flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
                with _fd(target, flags, 0o400) as destination:
                    self._read_card(active, destination)
            self._require_room()

    def publish(self, guest, session_folder):
        """Take only the card from the stopped, successfully verified worker."""
        with _storage_errors(), ExitStack() as stack:
            root = stack.enter_context(_fd(guest, DIRECTORY))
            _private(root, folder=True)
            role = stack.enter_context(_directory(root, "session"))
            session = stack.enter_context(_directory(role, session_folder))
            source = stack.enter_context(_fd(CARD_NAME, FILE, directory=session))
            with self._pending() as (name, fd):
                digest = stream_card(source, fd)
                if stream_card(fd) != digest:
                    raise ValueError("the copied +Drive does not match its source")
                target = self._name(digest)
                state = self._examine(digest)  # a read error ends this, nothing is replaced
                if state != "ok":
                    os.fchmod(fd, 0o400)
                    os.fsync(fd)
                    with self._kept_aside(target) if state == "damaged" else nullcontext():
                        os.rename(name, target, src_dir_fd=self.folder, dst_dir_fd=self.folder)
                    os.fsync(self.folder)
            if digest == self.index["active"]:
                self._confirm(self._archive)
            else:
                self._write_index(dict(self.index, active=digest, changed=_now()))

    @contextmanager
    def _kept_aside(self, target):
        """Give a damaged file a second name while a good copy takes its first.

        The first name exists throughout, whenever the process ends.
        """
        aside = f"{target}.damaged-{uuid.uuid4()}"
        folder = {"src_dir_fd": self.folder, "dst_dir_fd": self.folder}
        os.link(target, aside, follow_symlinks=False, **folder)
        try:
            yield
        except OSError:
            os.unlink(aside, dir_fd=self.folder)
            raise

    def _save_active(self, reason, name="", *, verified=True, **change):
        """Commit a snapshot of the active state together with ``change``."""
        saved = str(uuid.uuid4())
        entry = _entry(self.index["active"], _now(), name, reason, verified)
        snapshots = self.index["snapshots"] | {saved: entry}
        index = dict(self.index, snapshots=snapshots, **change)
        self._write_index(index, limit=META_LIMIT - META_RESERVE)
        return saved

    def _intact(self, digest):
        return digest is None or self._verify(digest) == "ok"

    def snapshot(self, name=""):
        with _storage_errors():
            name = name.strip() if isinstance(name, str) else name
            if not _label(name):
                raise StorageError(f"use up to {NAME_LIMIT} printable characters as a name")
            active = self.index["active"]
            if active is None:
                raise StorageError("there is no active +Drive to snapshot")
            self._read_card(active)
            return self._save_active("manual", name)

    def reset(self):
        """Make the next boot start blank. The old state becomes a snapshot.

        A damaged or unreadable active image does not block this. It stays in
        place and its snapshot is marked as unverified.
        """
        with _storage_errors():
            active = self.index["active"]
            if active is None:
                raise StorageError("there is no active +Drive to reset")
            return self._save_active(
                "reset", verified=self._intact(active), active=None, changed=_now()
            )

    def restore(self, snapshot):
        """Activate a verified snapshot and keep the old state as another one."""
        with _storage_errors():
            snapshots = self.index["snapshots"]
            if not _uuid(snapshot) or snapshot not in snapshots:
                raise StorageError("unknown +Drive snapshot")
            digest = snapshots[snapshot]["image"]
            if digest is not None:
                self._read_card(digest)
            return self._save_active(
                "restore",
                verified=self._intact(self.index["active"]),
                active=digest,
                changed=_now(),
            )


def main(argv=None):
    from .firmware import Catalog, CatalogError

    parser = argparse.ArgumentParser(description="Manage a virtual device's private +Drive")
    parser.add_argument("device_id", help="device UUID from the firmware manager")
    commands = parser.add_subparsers(dest="command", required=True)
    for command in ("status", "check", "reset"):
        commands.add_parser(command)
    commands.add_parser("snapshot").add_argument("--name", default="", help="optional label")
    commands.add_parser("restore").add_argument("snapshot_id")
    args = parser.parse_args(argv)
    try:
        store = DriveStore(args.device_id)
        # Only registered virtual devices may be opened with the management CLI.
        if not any(device.id == args.device_id for device in Catalog().snapshot().devices):
            raise StorageError("unknown managed virtual device")
        if args.command in ("status", "check"):
            result = getattr(store, args.command)()
            if result is None:
                raise StorageError(NO_STORAGE)
        elif args.command == "snapshot":
            result = {"snapshot_id": store.snapshot(args.name)}
        elif args.command == "reset":
            result = {"rollback_snapshot_id": store.reset()}
        else:
            result = {"rollback_snapshot_id": store.restore(args.snapshot_id)}
    except (CatalogError, StorageError) as exc:
        parser.exit(1, f"{exc}\n")
    print(json.dumps(result, indent=2))
    return 1 if args.command == "check" and not result["ok"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
