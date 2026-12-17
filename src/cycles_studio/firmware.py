"""Private firmware catalog and static reports for stock-only desktop launches."""

import errno
import hashlib
import lzma
import os
import sqlite3
import stat
import zipfile
import zlib
from contextlib import closing, contextmanager
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID, uuid4

from .adapter import ROOT, stock_gate

MAX_PACKAGE_BYTES = 8 * 1024**2
HISTORY_LIMIT = 100
READY_TO_BOOT = frozenset({"idle", "stopped", "failed"})
BOOT_RESULTS = {
    "starting": "Boot requested",
    "ready": "Guest display ready",
    "stopped": "Session ended",
    "cancelled": "Boot cancelled",
    "failed": "Session failed",
    "validation_failed": "Package recheck failed",
}
BOOT_ERRORS = {
    "firmware_rejected",
    "runtime_unavailable",
    "boot_failed",
    "guest_halted",
    "deadline_exceeded",
    "worker_died",
    "integrity",
    "cleanup_failed",
}


STOCK = "Model:Cycles OS 1.13"
BLOCKED = "Unverified · boot blocked"

# States of the current package file, as opposed to its catalog record.
VERIFIED = "Verified"
UNVERIFIED = "Unverified"
MODIFIED = "Modified"
MISSING = "Missing"
UNREADABLE = "Unreadable"
FAILED = "Validation failed"
PENDING = "Validation pending"
NOT_CHECKED = "Not checked"

# Anything the stock gate can raise while it parses an unknown package.
GATE_REJECTS = (
    OSError,
    ValueError,
    EOFError,
    RuntimeError,
    NotImplementedError,
    zipfile.BadZipFile,
    zlib.error,
    lzma.LZMAError,
)


class CatalogError(ValueError):
    """A fixed, display-safe message about a catalog operation.

    `state` is set when the error describes the current package file, and
    `current` when that file could be fingerprinted.
    """

    def __init__(self, message, state=None, current=None):
        super().__init__(message)
        self.state = state
        self.current = current


@dataclass(frozen=True)
class Firmware:
    id: str
    path: str
    sha256: str
    size: int
    stock: bool

    @property
    def label(self):
        return Path(self.path).name

    @property
    def compatibility(self):
        return STOCK if self.stock else BLOCKED


@dataclass(frozen=True)
class PackageCheck:
    """One reading of a cataloged path. It says nothing about later changes.

    `current` is the fingerprint that was read, if there was one.
    """

    firmware_id: str | None
    state: str
    message: str = ""
    when: str = ""
    current: Firmware | None = None


@dataclass(frozen=True)
class Device:
    id: str
    name: str
    firmware_id: str


@dataclass(frozen=True)
class BootEvent:
    when: str
    device_id: str
    sha256: str
    result: str
    error: str | None


@dataclass(frozen=True)
class CatalogView:
    firmware: tuple[Firmware, ...] = ()
    devices: tuple[Device, ...] = ()
    events: tuple[BootEvent, ...] = ()


@dataclass(frozen=True)
class Launch:
    device_id: str
    path: str
    sha256: str


def state_folder():
    xdg = Path(os.environ.get("XDG_STATE_HOME", ""))
    root = xdg if xdg.is_absolute() else Path.home() / ".local/state"
    return root / "cycles-studio"


def utc_now():
    return datetime.now(UTC).isoformat(timespec="seconds")


def _read_package(source):
    irregular = CatalogError("Choose a regular package of up to 8 MiB.", MODIFIED)
    try:
        fd = os.open(source, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        try:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or info.st_size > MAX_PACKAGE_BYTES:
                raise irregular
            with os.fdopen(fd, "rb", closefd=False) as stream:
                data = stream.read(MAX_PACKAGE_BYTES + 1)
        finally:
            os.close(fd)
    except (FileNotFoundError, NotADirectoryError):
        raise CatalogError("The package is missing from its saved location.", MISSING) from None
    except OSError as exc:
        if exc.errno == errno.ELOOP:
            raise irregular from None
        raise CatalogError("Cannot read this local package.", UNREADABLE) from None
    if len(data) > MAX_PACKAGE_BYTES:
        raise irregular
    return data


def inspect_package(source):
    """Fingerprint a bounded regular file and classify it with the existing stock gate."""
    source = Path(source).absolute()
    if source.suffix.lower() not in {".zip", ".syx"}:
        raise CatalogError("Choose a local ZIP or SYX package.")
    data = _read_package(source)
    digest = hashlib.sha256(data).digest()
    try:
        _, verified_digest = stock_gate().stock_bytes(source)
        stock = True
    except GATE_REJECTS:
        # The gate reads the path again. Its verdict belongs to this
        # fingerprint only if the bytes are still the same.
        verified_digest = hashlib.sha256(_read_package(source)).digest()
        stock = False
    if digest != verified_digest:
        raise CatalogError("The package changed during validation.", MODIFIED)
    return Firmware(str(uuid4()), str(source), digest.hex(), len(data), stock)


def _match(item, current, when):
    """Judge one record by a fingerprint that was read from its path."""
    message = ""
    if item.sha256 != current.sha256:
        state, message = MODIFIED, "The file at this path is now a different package."
    elif not current.stock:
        state = UNVERIFIED
    else:
        state = VERIFIED
        if not item.stock:
            message = "Add the package again to update its catalog record."
    return PackageCheck(item.id, state, message, when, current)


def path_checks(packages, path, check):
    """Apply one reading of `path` to every record of that path.

    Records of the same path have different hashes, so at most one of them can
    match the file. Without a fingerprint the reading holds for all of them.
    """
    checks = {}
    for item in packages:
        if item.path != path:
            continue
        if item.id == check.firmware_id:
            checks[item.id] = check
        elif check.current is not None:
            checks[item.id] = _match(item, check.current, check.when)
        else:
            checks[item.id] = replace(check, firmware_id=item.id)
    return checks


def validation_report(item, check=None):
    """Current file state and stored identity, kept apart. No source path."""
    check = check or PackageCheck(item.id, NOT_CHECKED)
    lines = [f"Current file: {check.state}" + (f" at {check.when}" if check.when else "")]
    if check.message:
        lines.append(check.message)
    if check.state in {VERIFIED, UNVERIFIED}:
        identity = f"Stock identity: {STOCK}" if check.state == VERIFIED else BLOCKED
        lines += ["The file matched its cataloged SHA-256 at that time.", identity]
    else:
        lines += [
            "",
            "Catalog record from when the package was added. It does not verify the current file.",
            f"Recorded identity: {item.compatibility}",
        ]
    lines += [
        f"Package type: {Path(item.path).suffix[1:].upper()}",
        f"Package size: {item.size:,} bytes",
        f"Package SHA-256: {item.sha256}",
        "Scope: local package identity and stock compatibility.",
    ]
    return "\n".join(lines)


def comparison_report(left, right, left_check=None, right_check=None):
    identity = "Identical package bytes" if left.sha256 == right.sha256 else "Different packages"
    if left.stock and right.stock:
        compatibility = "Both records name the same recognized stock OS payload."
    else:
        compatibility = "An unverified package has no accepted firmware identity."
    return (
        "Comparison of catalog records. The current files were not read.\n"
        f"{identity}\n{compatibility}\n\n"
        f"Package A\n{validation_report(left, left_check)}\n\n"
        f"Package B\n{validation_report(right, right_check)}"
    )


SCHEMA = (
    """CREATE TABLE IF NOT EXISTS firmware (
        id TEXT PRIMARY KEY, path TEXT NOT NULL, sha256 TEXT NOT NULL, size INTEGER NOT NULL,
        stock INTEGER NOT NULL, UNIQUE(path, sha256)
    )""",
    """CREATE TABLE IF NOT EXISTS device (
        id TEXT PRIMARY KEY, name TEXT NOT NULL, firmware_id TEXT NOT NULL REFERENCES firmware(id)
    )""",
    """CREATE TABLE IF NOT EXISTS boot (
        seq INTEGER PRIMARY KEY, timestamp TEXT NOT NULL, device_id TEXT NOT NULL,
        sha256 TEXT NOT NULL, result TEXT NOT NULL, error TEXT
    )""",
)


class Catalog:
    """Persistent metadata. Opening or reading an empty catalog creates no files."""

    def __init__(self, folder=None):
        self.folder = Path(folder) if folder is not None else state_folder()

    @contextmanager
    def _db(self, *, write=False):
        folder = self.folder
        if folder.resolve().is_relative_to(ROOT):
            raise CatalogError("The firmware catalog must be outside the Studio checkout.")
        path = folder / "firmware.sqlite3"
        try:
            if write:
                folder.mkdir(mode=0o700, parents=True, exist_ok=True)
            if not folder.exists() and not folder.is_symlink():
                yield None
                return
            info = folder.lstat()
            if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
                raise CatalogError("The firmware catalog folder must be private.")
            if write:
                try:
                    fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
                except FileExistsError:
                    pass
                else:
                    os.close(fd)
            elif not path.exists() and not path.is_symlink():
                yield None
                return
            info = path.lstat()
            if (
                not stat.S_ISREG(info.st_mode)
                or info.st_uid != os.getuid()
                or info.st_mode & 0o077
                or info.st_nlink != 1
            ):
                raise CatalogError("The firmware catalog file must be private.")
            # Readers also need "rw". SQLite must roll back the journal that a
            # crash during a write leaves behind. This mode never creates a file.
            uri = f"{path.absolute().as_uri()}?mode=rw"
            with closing(sqlite3.connect(uri, uri=True)) as db:
                db.execute("PRAGMA foreign_keys = ON")
                db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
                with db:
                    version = db.execute("PRAGMA user_version").fetchone()[0]
                    if version == 0 and write:
                        for statement in SCHEMA:
                            db.execute(statement)
                        db.execute("PRAGMA user_version = 1")
                    elif version == 0 and not info.st_size:
                        yield None
                        return
                    elif version != 1:
                        raise CatalogError("This firmware catalog version is unsupported.")
                    yield db
        except (OSError, sqlite3.Error):
            raise CatalogError("Could not access the private firmware catalog.") from None

    def snapshot(self):
        with self._db() as db:
            if db is None:
                return CatalogView()
            return CatalogView(
                tuple(
                    Firmware(*row[:4], bool(row[4]))
                    for row in db.execute("SELECT * FROM firmware ORDER BY stock DESC, path, id")
                ),
                tuple(Device(*row) for row in db.execute("SELECT * FROM device ORDER BY name, id")),
                tuple(
                    BootEvent(*row)
                    for row in db.execute(
                        """SELECT timestamp, device_id, sha256, result, error
                        FROM boot ORDER BY seq DESC LIMIT ?""",
                        (HISTORY_LIMIT,),
                    )
                ),
            )

    def add_firmware(self, source):
        item = inspect_package(source)
        with self._db(write=True) as db:
            db.execute(
                """INSERT INTO firmware VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(path, sha256) DO UPDATE SET stock = excluded.stock""",
                (item.id, item.path, item.sha256, item.size, item.stock),
            )
            stored = db.execute(
                "SELECT id FROM firmware WHERE path = ? AND sha256 = ?", (item.path, item.sha256)
            ).fetchone()[0]
        return _match(replace(item, id=stored), item, utc_now())

    def remove_firmware(self, firmware_id):
        with self._db(write=True) as db:
            if db.execute("SELECT 1 FROM device WHERE firmware_id = ?", (firmware_id,)).fetchone():
                raise CatalogError("Choose a different package for devices using this firmware.")
            db.execute("DELETE FROM firmware WHERE id = ?", (firmware_id,))

    def save_device(self, name, firmware_id, device_id=None):
        name = name.strip()
        if not name or len(name) > 80 or not name.isprintable():
            raise CatalogError("Enter a device name of 1 to 80 printable characters.")
        with self._db(write=True) as db:
            match = db.execute("SELECT stock FROM firmware WHERE id = ?", (firmware_id,)).fetchone()
            if match != (1,):
                raise CatalogError("Choose a verified stock package for the virtual device.")
            if device_id is None:
                device_id = str(uuid4())
                db.execute("INSERT INTO device VALUES (?, ?, ?)", (device_id, name, firmware_id))
            elif not db.execute(
                "UPDATE device SET name = ?, firmware_id = ? WHERE id = ?",
                (name, firmware_id, device_id),
            ).rowcount:
                raise CatalogError("This virtual device is no longer in the catalog.")
        return device_id

    def validate(self, item):
        current = inspect_package(item.path)
        if current.sha256 != item.sha256:
            raise CatalogError(
                "The package changed. Add the current file to catalog it again.",
                MODIFIED,
                current,
            )
        return current

    def check(self, item):
        """Validate without raising, so that every outcome replaces the last one."""
        try:
            return _match(item, self.validate(item), utc_now())
        except CatalogError as exc:
            return PackageCheck(item.id, exc.state or FAILED, str(exc), utc_now(), exc.current)
        except Exception:
            message = "The package validation could not complete."
            return PackageCheck(item.id, FAILED, message, utc_now())

    def _saved_device(self, device_id):
        """Read a device and its package in one transaction."""
        view = self.snapshot()
        device = next((device for device in view.devices if device.id == device_id), None)
        if device is None:
            raise CatalogError("This virtual device is no longer in the catalog.")
        return device, next(item for item in view.firmware if item.id == device.firmware_id)

    def prepare_launch(self, device_id, firmware_id=None):
        """Recheck the saved package. `firmware_id` is the one the user was shown."""
        changed = "This virtual device changed in the catalog. Review it and retry."
        device, item = self._saved_device(device_id)
        if firmware_id not in (None, device.firmware_id):
            raise CatalogError(changed)
        launch = Launch(device_id, item.path, item.sha256)
        try:
            if not item.stock or not self.validate(item).stock:
                raise CatalogError("Only a verified stock package can boot.", UNVERIFIED)
        except CatalogError:
            self.record_boot(launch, "validation_failed")
            raise
        # Validation takes time, and another process may have saved meanwhile.
        if self._saved_device(device_id) != (device, item):
            raise CatalogError(changed)
        return launch

    def record_boot(self, launch, result, error=None):
        if result not in BOOT_RESULTS:
            raise CatalogError("Unknown managed session result.")
        try:
            device_id = str(UUID(launch.device_id))
            if len(launch.sha256) != 64 or len(bytes.fromhex(launch.sha256)) != 32:
                raise ValueError
        except ValueError:
            raise CatalogError("Invalid managed session identity.") from None
        with self._db(write=True) as db:
            db.execute(
                """INSERT INTO boot (timestamp, device_id, sha256, result, error)
                VALUES (?, ?, ?, ?, ?)""",
                (
                    utc_now(),
                    device_id,
                    launch.sha256,
                    result,
                    None if error is None else error if error in BOOT_ERRORS else "session_error",
                ),
            )
            db.execute(
                """DELETE FROM boot WHERE seq IN
                (SELECT seq FROM boot ORDER BY seq DESC LIMIT -1 OFFSET ?)""",
                (HISTORY_LIMIT,),
            )
