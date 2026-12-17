"""Application-facing process adapter for one confined emulator worker.

One ``EmulatorSession`` owns one worker process, one private workspace under
/tmp and one verified stock firmware copy. Calls block the calling thread
until the worker answers or a deadline passes. Only ``request_cancel`` may be
called from another thread. Linux x86-64 only, like the P02 confinement.
"""

import enum
import hashlib
import importlib.util
import os
import platform
import shutil
import signal
import subprocess
import tempfile
import threading
import time
import weakref
import zipfile
import zlib
from contextlib import ExitStack
from dataclasses import dataclass
from pathlib import Path

from . import errors
from . import protocol as p
from .drive_image import CARD_NAME
from .storage import DriveStore

ROOT = Path(__file__).resolve().parents[2]
PYTHON = ROOT / ".cycles/digiemu/.venv/bin/python"
WORKER = Path(__file__).resolve().with_name("worker.py")
PREFIX = "cycles-p03-"
_GATE = None


def stock_gate():
    """-> the P02 launcher module, which owns the stock hash gate."""
    global _GATE
    if _GATE is None:
        path = ROOT / "scripts/stock.py"
        spec = importlib.util.spec_from_file_location("_cycles_p02_stock", path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        _GATE = module
    return _GATE


class State(enum.Enum):
    IDLE = "idle"
    STARTING = "starting"  # worker spawned, confinement and runtime checks pending
    ISOLATED = "isolated"  # confined and verified; no guest is running
    BOOTING = "booting"
    READY = "ready"  # guest mounted its +Drive and drew a settled main UI
    STOPPING = "stopping"
    STOPPED = "stopped"
    FAILED = "failed"


@dataclass(frozen=True)
class Deadlines:
    """Seconds of host wall time. Expiry kills the worker."""

    handshake: float = 120.0
    boot: float = 1800.0
    command: float = 120.0
    stop: float = 30.0
    cancel_grace: float = 15.0
    kill: float = 10.0


@dataclass(frozen=True)
class Progress:
    step: str
    overall: float


@dataclass(frozen=True)
class Ready:
    mounted: bool
    card: str
    emulated_ms: float
    frames: int


@dataclass(frozen=True)
class Advance:
    emulated_ms: float
    frames: int
    pcm_frames: int
    halted: bool


@dataclass(frozen=True)
class LcdFrame:
    """128 x 64, row-major, one bit per pixel, most significant bit leftmost."""

    sequence: int
    emulated_ms: float
    data: bytes
    width: int = p.LCD_WIDTH
    height: int = p.LCD_HEIGHT

    def pixel(self, x, y):
        return bool(self.data[y * self.width // 8 + x // 8] & (0x80 >> (x % 8)))

    def lit(self):
        return sum(bin(byte).count("1") for byte in self.data)


@dataclass(frozen=True)
class PcmBlock:
    """Signed 16-bit little-endian interleaved stereo at 48 kHz."""

    start_frame: int
    dropped: int
    data: bytes
    rate: int = p.PCM_RATE
    channels: int = 2

    @property
    def frames(self):
        return len(self.data) // 4

    def peaks(self):
        words = memoryview(self.data).cast("h") if self.data else []
        return [max((abs(w) for w in words[i::2]), default=0) for i in (0, 1)]


@dataclass(frozen=True)
class StopReport:
    started: bool
    graceful: bool
    exit_code: int | None
    workspace_removed: bool
    source_unchanged: bool | None
    copy_unchanged: bool | None
    storage_committed: bool | None = None


def _sha256(path):
    with open(path, "rb") as f:
        return hashlib.file_digest(f, "sha256").digest()


def _typed(code, detail=""):
    cls, text = errors.BY_CODE.get(code, (errors.ProtocolError, "protocol error"))
    return cls(f"{text}: {detail}" if detail else text)


class _Resources:
    """The one owner of a session's worker, pipe descriptors and workspace.

    Normal teardown and the garbage-collection fallback both release through
    this object. A descriptor leaves ``fds`` before it is closed, so a second
    release never closes a number that the process has since reused.
    """

    def __init__(self, workspace):
        self.workspace = workspace
        self.proc = None
        self.fds = {}
        self.drive_lease = ExitStack()

    def pipe(self, read, write):
        """Create one pipe and record both ends under the given names."""
        r, w = os.pipe()  # creates both descriptors or neither
        self.fds[read], self.fds[write] = r, w
        return r, w

    def close(self, *names):
        for name in names:
            fd = self.fds.pop(name, None)
            if fd is not None:
                os.close(fd)

    def close_all(self):
        self.close(*list(self.fds))

    def reap(self):
        """Last-resort cleanup if a session is collected without stop()."""
        proc = self.proc
        if proc is not None and proc.poll() is None:
            proc.kill()
            proc.wait()
        self.close_all()
        if self.workspace is not None:
            shutil.rmtree(self.workspace, ignore_errors=True)
        self.drive_lease.close()


class EmulatorSession:
    """A stock Model:Cycles 1.13 session, or a guest-free isolation probe."""

    def __init__(
        self, firmware=None, *, mode="stock", deadlines=None, execution="baseline", debug=False
    ):
        if mode not in p.MODES:
            raise errors.InvalidArgument("mode must be 'stock' or 'probe'")
        if (mode == "probe") != (firmware is None):
            raise errors.InvalidArgument("stock needs firmware, a probe takes none")
        if execution not in p.EXECUTION_MODES or (mode == "probe" and execution != "baseline"):
            raise errors.InvalidArgument("invalid execution mode")
        if type(debug) is not bool or (debug and (mode, execution) != ("stock", "baseline")):
            raise errors.InvalidArgument("debugging needs a baseline stock session")
        self.mode = mode
        self.execution = execution
        self._debug = debug
        self.deadlines = deadlines or Deadlines()
        self._source = Path(firmware) if firmware is not None else None
        self._state = State.IDLE
        self._error = None
        self._report = None
        self._cancel = threading.Event()
        self._proc = None
        self._workspace = None
        self._resources = None
        self._digest = None
        self._cmd = self._reader = None
        self._next = 0
        self._hello = None
        self._finalizer = None
        self._storage = self._drive = None

    @classmethod
    def probe(cls, deadlines=None):
        return cls(None, mode="probe", deadlines=deadlines)

    # -- public state ---------------------------------------------------------
    @property
    def state(self):
        return self._state

    @property
    def error(self):
        """The failure that ended the session, if any."""
        return self._error

    @property
    def landlock_abi(self):
        return self._hello["landlock_abi"] if self._hello else None

    def request_cancel(self):
        """Thread-safe. Cancels a start in progress. No effect afterwards."""
        self._cancel.set()

    # -- lifecycle ------------------------------------------------------------
    def start(self, progress=None, cancel=None, *, expected_sha256=None, storage=None):
        """Spawn, confine and verify the worker; for stock, boot to READY.

        ``progress(Progress)`` hears boot steps. ``cancel()`` is polled while
        waiting. -> Ready for stock, None for a probe (state ISOLATED).
        """
        if self._state is not State.IDLE:
            raise errors.InvalidState(f"start needs state idle, not {self._state.value}")
        self._state = State.STARTING
        try:
            data = None
            if storage is not None and self._debug:
                raise errors.InvalidArgument("debugging needs a disposable +Drive")
            if storage is not None and (
                self.mode != "stock" or not isinstance(storage, DriveStore)
            ):
                raise errors.InvalidArgument("persistent +Drive needs a stock device store")
            self._storage = storage
            if self.mode == "stock":
                data = self._verify_source(expected_sha256)
            self._require_runtime()
            self._spawn(data)
            self._hello = self._wait(None, None, self.deadlines.handshake, None, cancel)
            if self._hello["mode"] != self.mode:
                raise errors.ProtocolError("worker started in the wrong mode")
            self._state = State.ISOLATED
            if self.mode == "probe":
                return None
            self._state = State.BOOTING
            result = self._call("boot", {}, self.deadlines.boot, progress, cancel)
            self._state = State.READY
            return Ready(**result)
        except errors.StudioError as exc:
            self._fail(exc)
            raise
        except BaseException as exc:
            self._fail(errors.StudioError("start interrupted"))
            raise exc

    def stop(self):
        """Stop the worker, verify inputs and remove the workspace. Idempotent."""
        if self._report is not None:
            return self._report
        if self._state in (State.STARTING, State.BOOTING):
            raise errors.InvalidState("a start is in progress, use request_cancel()")
        if self._state is State.IDLE:
            self._state = State.STOPPED
            self._report = StopReport(False, False, None, True, None, None)
            return self._report
        self._state = State.STOPPING
        failure = self._teardown(graceful=True)
        if self._state is State.STOPPING:  # a failed stop request leaves FAILED
            if failure is not None:
                self._error = failure
                self._state = State.FAILED
            else:
                self._state = State.STOPPED
        return self._report

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        if self._state in (State.STARTING, State.BOOTING):
            self._fail(errors.Cancelled("context exited during start"))
        else:
            self.stop()

    # -- operations -----------------------------------------------------------
    def invoke(self, op, **args):
        """Validate and run one protocol operation. -> its validated result."""
        try:
            p.check_operation(op, args)
        except p.Violation as exc:
            raise _typed(exc.code, exc.detail) from None
        if op in ("boot", "stop"):
            raise errors.InvalidCommand(f"use start() or stop(), not {op}")
        allowed = (
            (State.READY, State.ISOLATED) if op in ("status", "diagnostics") else (State.READY,)
        )
        if self._state not in allowed:
            raise errors.InvalidState(f"{op} is not available in state {self._state.value}")
        if op in p.DEBUG_OPS and not self._debug:
            raise errors.Unsupported("debugging was not enabled for this session")
        return self._call(op, args, self.deadlines.command)

    def check_worker(self):
        """Notice a worker that ended between requests. Sends it nothing.

        Call this from the thread that owns the session. Like any request that
        meets a dead worker, it cleans up and raises ``WorkerDied``."""
        if self._state not in (State.READY, State.ISOLATED):
            raise errors.InvalidState(f"no worker to check in state {self._state.value}")
        if self._proc.poll() is not None:
            self._fail(self._died())
            raise self._error

    def status(self):
        return self.invoke("status")

    def diagnostics(self):
        """Aggregate, path-free facts. Raw worker logs are never returned."""
        return dict(self.invoke("diagnostics"), protocol=p.VERSION, state=self._state.value)

    def press(self, control, *, velocity=None):
        """Press a control. An explicit velocity (1..127) is valid for pads."""
        if velocity is None:
            return self.invoke("press", control=control)
        return self.invoke("press", control=control, velocity=velocity)

    def release(self, control):
        return self.invoke("release", control=control)

    def turn(self, encoder, detents):
        return self.invoke("turn", encoder=encoder, detents=detents)

    def advance(self, ms):
        return Advance(**self.invoke("advance", ms=ms))

    def lcd(self):
        return LcdFrame(**self.invoke("lcd"))

    def leds(self):
        """Return the lit ModelPanel LED IDs as an immutable set."""
        return frozenset(self.invoke("leds")["lit"])

    def debug_registers(self):
        """Read the ColdFire general registers, PC and SR at a worker command boundary."""
        return self.invoke("debug_registers")

    def debug_memory(self, address, size):
        """Read only already-mapped bytes in the guest's canonical DDR range."""
        return self.invoke("debug_memory", address=address, size=size)["data"]

    def pcm(self, max_frames=p.MAX_PCM_FRAMES):
        result = self.invoke("pcm", max_frames=max_frames)
        if len(result["data"]) // 4 > max_frames:
            self._fail(errors.ProtocolError("worker returned more PCM than requested"))
            raise self._error
        return PcmBlock(**result)

    # -- internals ------------------------------------------------------------
    def _verify_source(self, expected_sha256=None):
        gate = stock_gate()
        try:
            data, digest = gate.stock_bytes(self._source)
        except (ValueError, OSError, zipfile.BadZipFile, zlib.error) as exc:
            raise errors.FirmwareRejected(str(exc)) from None
        if expected_sha256 is not None and digest.hex() != expected_sha256:
            raise errors.IntegrityError("the selected firmware package changed before launch")
        self._digest = digest
        return data

    def _require_runtime(self):
        if os.uname().sysname != "Linux" or platform.machine() != "x86_64":
            raise errors.RuntimeUnavailable("the confined worker needs x86-64 Linux")
        if not PYTHON.is_file() or not os.access(PYTHON, os.X_OK):
            raise errors.RuntimeUnavailable("missing P01 runtime, run scripts/setup.py first")

    def _spawn(self, data):
        work = Path(tempfile.mkdtemp(prefix=PREFIX, dir="/tmp"))
        self._workspace = work
        res = self._resources = _Resources(work)
        # Registered before anything else exists, so every later failure and
        # an abandoned session are both covered by the same owner.
        self._finalizer = weakref.finalize(self, res.reap)
        folder = work / "input"
        folder.mkdir(mode=0o700)
        if data is not None:
            gate = stock_gate()
            fd = os.open(folder / gate.NAME, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "wb") as copy:
                copy.write(data)
            os.chmod(folder / gate.NAME, 0o400)
        if self._storage is not None:
            self._drive = res.drive_lease.enter_context(self._storage.lease())
            self._drive.stage(folder / CARD_NAME)
        cmd_r, cmd_w = res.pipe("cmd_r", "cmd_w")
        reply_r, reply_w = res.pipe("reply_r", "reply_w")
        guest = str(work / "guest")
        try:
            with (work / "worker.log").open("xb") as log:
                self._proc = res.proc = subprocess.Popen(
                    [PYTHON, "-IBu", WORKER, self.mode, str(cmd_r), str(reply_w)],
                    cwd=work,
                    env={
                        "HOME": guest,
                        "TMPDIR": guest,
                        "LANG": "C.UTF-8",
                        "CYCLES_WORKER_EXECUTION": self.execution,
                        "CYCLES_WORKER_STORAGE": "persistent" if self._drive else "disposable",
                        "CYCLES_WORKER_DEBUG": "1" if self._debug else "0",
                    },
                    stdin=subprocess.DEVNULL,
                    stdout=log,
                    stderr=log,
                    close_fds=True,
                    pass_fds=(cmd_r, reply_w),
                    umask=0o077,
                )
        finally:
            # The child holds its own copies. The parent ends stay with the
            # owner and close in _teardown or reap, never here.
            res.close("cmd_r", "reply_w")
        self._cmd = cmd_w
        self._reader = p.Reader(reply_r, p.MAX_REPLY)

    def _died(self):
        try:
            code = self._proc.wait(timeout=self.deadlines.kill)
        except subprocess.TimeoutExpired:
            code = None
        return errors.WorkerDied(f"worker ended unexpectedly (exit {code})", code)

    def _call(self, op, args, seconds, progress=None, cancel=None):
        if self._proc is None or self._report is not None:
            raise errors.InvalidState("no worker is running")
        self._next += 1
        ident = self._next
        try:
            p.write_frame(self._cmd, p.request(ident, op, args), p.MAX_REQUEST)
        except p.Violation as exc:
            raise _typed(exc.code, exc.detail) from None
        except OSError:
            self._fail(self._died())
            raise self._error from None
        try:
            return self._wait(ident, op, seconds, progress, cancel, args=args)
        except p.Refusal as refusal:
            exc = _typed(refusal.code)
            if refusal.code == "boot_failed":
                step = refusal.step
                exc = errors.BootFailed(f"{exc}" + (f" at step {step}" if step else ""), step)
            if refusal.code in ("boot_failed", "cancelled", "internal"):
                self._fail(exc)  # the worker exits after these
            raise exc from None
        except errors.StudioError as exc:
            self._fail(exc)
            raise

    def _wait(self, ident, op, seconds, progress, cancel, *, args=None):
        """-> the hello event (ident None) or the validated reply to ``ident``."""
        until = time.monotonic() + seconds
        cancelling = None
        while True:
            now = time.monotonic()
            if cancelling is None and (self._cancel.is_set() or (cancel and cancel())):
                if self._state is State.BOOTING:
                    # The worker turns SIGTERM into first_run's cancel flag.
                    self._proc.send_signal(signal.SIGTERM)
                    cancelling = now + self.deadlines.cancel_grace
                elif self._state is State.STARTING:
                    raise errors.Cancelled("start cancelled before the worker was ready")
            limit = until if cancelling is None else min(until, cancelling)
            try:
                message = self._reader.read(limit)
            except p.Expired:
                if cancelling is not None:
                    raise errors.Cancelled("cancelled; the worker was killed") from None
                raise errors.DeadlineExceeded(f"no reply within {seconds:g} s") from None
            except p.Closed:
                if cancelling is not None:
                    raise errors.Cancelled("cancelled; the worker exited") from None
                raise self._died() from None
            except p.Violation as exc:
                raise errors.ProtocolError(f"invalid worker frame: {exc.detail}") from None
            if message is None:
                continue
            try:
                if "event" in message:
                    name, fields = p.check_event(message)
                    if name == "hello" and ident is None and self._hello is None:
                        return fields
                    if name == "progress" and self._state is State.BOOTING and op == "boot":
                        if progress is not None:
                            progress(Progress(**fields))
                        continue
                    raise p.Violation("internal", f"unexpected {name} event")
                if ident is None:
                    raise p.Violation("internal", "reply before hello")
                return p.check_reply(message, ident, op, args)
            except p.Violation as exc:
                raise errors.ProtocolError(f"invalid worker message: {exc.detail}") from None

    def _fail(self, exc):
        if self._report is not None:
            return
        self._error = exc
        self._teardown(graceful=False)
        self._state = State.STOPPED if isinstance(exc, errors.Cancelled) else State.FAILED

    def _teardown(self, graceful):
        """Stop the worker, check inputs, remove the workspace and write the
        report. -> the failure a graceful stop observed, or None."""
        proc = self._proc
        clean = False
        code = None
        failure = None
        if proc is not None:
            if graceful and proc.poll() is None:
                try:
                    clean = self._call("stop", {}, self.deadlines.stop)["stopped"]
                except errors.StudioError as exc:
                    clean = False
                    failure = exc
                if self._report is not None:  # _call failed and tore down already
                    return None
            elif graceful:
                # The worker ended before anything asked it to: stop() is the
                # first to observe the death, so record it as one.
                failure = self._died()
            code, forced = self._halt(proc, wait=self.deadlines.stop if clean else 0.0)
            if clean and forced:
                failure = errors.DeadlineExceeded(
                    f"the worker did not exit within {self.deadlines.stop:g} s of stopping"
                )
            elif clean and code != 0:
                failure = errors.WorkerDied(f"worker ended unexpectedly (exit {code})", code)
        if self._resources is not None:
            self._resources.close_all()
        self._cmd = self._reader = None
        source = copy = None
        work = self._workspace
        if work is not None and self.mode == "stock" and self._digest is not None:
            name = work / "input" / stock_gate().NAME
            try:
                copy = _sha256(name).hex() == stock_gate().SHA
            except OSError:
                copy = False
            try:
                source = hashlib.sha256(self._source.read_bytes()).digest() == self._digest
            except OSError:
                source = False
        committed = None if self._storage is None else False
        if self._drive is not None and clean and code == 0 and failure is None:
            if source is not True or copy is not True:
                failure = errors.IntegrityError("firmware changed before +Drive commit")
            else:
                try:
                    self._drive.publish(work / "guest", f"mc-{stock_gate().SHA[:10]}")
                    committed = True
                except errors.StorageError as exc:
                    failure = exc
        if work is not None:
            # Remove only the directory this session created, after the worker exited.
            shutil.rmtree(work, ignore_errors=True)
        if self._resources is not None:
            self._resources.drive_lease.close()
        if self._finalizer is not None:
            self._finalizer.detach()
        self._report = StopReport(
            started=proc is not None,
            graceful=clean and code == 0,
            exit_code=code,
            workspace_removed=work is None or not work.exists(),
            source_unchanged=source,
            copy_unchanged=copy,
            storage_committed=committed,
        )
        return failure

    def _halt(self, proc, wait):
        """-> (exit code, True if a signal from here was needed)."""
        forced = False
        for action, seconds in (
            (None, wait),
            (proc.terminate, self.deadlines.kill),
            (proc.kill, self.deadlines.kill),
        ):
            if action is not None and proc.poll() is None:
                action()
                forced = True
            try:
                return proc.wait(timeout=seconds), forced
            except subprocess.TimeoutExpired:
                continue
        return proc.wait(), forced
