"""P03 worker lifecycle with real confined workers.

ProbeLifecycle needs only the P01 runtime: its worker is confined and
verified but runs no guest. StockSession needs local OS 1.13 through
CYCLES_STOCK and skips explicitly without it.
"""

import gc
import hashlib
import os
import signal
import sys
import threading
import time
import unittest
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "src"), str(ROOT)]

from cycles_studio import adapter, errors  # noqa: E402
from cycles_studio import protocol as p  # noqa: E402
from tests.own_workspaces import OwnWorkspaces  # noqa: E402

STOCK = os.getenv("CYCLES_STOCK")


def descriptors():
    return len(os.listdir("/proc/self/fd"))


def raw(session, message):
    """Send a frame that bypasses the parent's checks. -> the worker's reply."""
    p.write_frame(session._cmd, message, p.MAX_REQUEST)
    until = time.monotonic() + 30
    while (reply := session._reader.read(until)) is None:
        pass
    return reply


class Lifecycle(unittest.TestCase):
    def assertGone(self, session, state):
        self.assertIs(session.state, state)
        self.assertIsNotNone(session._proc.returncode)
        self.assertFalse(session._workspace.exists())
        report = session.stop()
        self.assertTrue(report.workspace_removed)
        self.assertIs(session.stop(), report)
        return report


@unittest.skipUnless(adapter.PYTHON.is_file(), "P01 runtime absent, run setup.py")
class ProbeLifecycle(Lifecycle):
    def test_probe_is_isolated_not_ready(self):
        with adapter.EmulatorSession.probe() as session:
            self.assertIsNone(session.start())
            self.assertIs(session.state, adapter.State.ISOLATED)
            self.assertGreaterEqual(session.landlock_abi, 5)
            info = session.diagnostics()
            self.assertEqual((info["mode"], info["booted"], info["device"]), ("probe", False, None))
            self.assertTrue(info["runtime_verified"])
            for call in (lambda: session.advance(1), session.lcd, lambda: session.press("PLAY")):
                with self.assertRaises(errors.InvalidState):
                    call()
            with self.assertRaises(errors.InvalidState):
                session.start()
        report = self.assertGone(session, adapter.State.STOPPED)
        self.assertTrue(report.graceful)
        self.assertEqual(report.exit_code, 0)

    def test_worker_rejects_bad_frames(self):
        with adapter.EmulatorSession.probe() as session:
            session.start()
            cases = [
                ({"v": 2, "id": 1, "op": "status", "args": {}}, "protocol_version"),
                ({"v": 1, "id": 2, "op": "format_card", "args": {}}, "invalid_command"),
                ({"v": 1, "id": 3, "op": "snapshot", "args": {}}, "unsupported"),
                ({"v": 1, "id": 4, "op": "advance", "args": {"ms": 10**6}}, "limit_exceeded"),
                ({"v": 1, "id": 5, "op": "press", "args": {"control": 3}}, "invalid_argument"),
                ({"v": 1, "id": 6, "op": "boot", "args": {}}, "invalid_state"),
                ({"v": 1, "id": 7, "op": "advance", "args": {"ms": 10}}, "invalid_state"),
            ]
            for message, code in cases:
                with self.subTest(code=code):
                    reply = raw(session, message)
                    self.assertEqual(
                        reply, {"v": 1, "id": message["id"], "ok": False, "error": {"code": code}}
                    )
            # A frame that is not JSON cannot be attributed to a request.
            os.write(session._cmd, p.HEADER.pack(1) + b"{")
            until = time.monotonic() + 30
            while (reply := session._reader.read(until)) is None:
                pass
            self.assertEqual(reply["id"], 0)
            self.assertEqual(session.status()["booted"], False)
        self.assertGone(session, adapter.State.STOPPED)

    def test_worker_refuses_debugging(self):
        """The worker decides itself, whatever the parent asks."""
        with adapter.EmulatorSession.probe() as session:
            session.start()
            memory = {"address": p.DEBUG_DDR_START, "size": 1}
            for ident, (op, args, code) in enumerate(
                (
                    ("debug_registers", {}, "invalid_state"),
                    ("debug_memory", memory, "invalid_state"),
                    ("debug_memory", dict(memory, size=257), "limit_exceeded"),
                    ("debug_memory", dict(memory, address=0), "invalid_argument"),
                ),
                start=1,
            ):
                reply = raw(session, {"v": 1, "id": ident, "op": op, "args": args})
                self.assertEqual(reply["error"], {"code": code})
        self.assertGone(session, adapter.State.STOPPED)
        session = adapter.EmulatorSession.probe()
        session._debug = True  # what the constructor refuses
        with self.assertRaises(errors.WorkerDied):
            session.start()
        self.assertGone(session, adapter.State.FAILED)

    def assertDied(self, session):
        """FAILED with WorkerDied and SIGKILL's exit code, cleaned up once."""
        self.assertIsInstance(session.error, errors.WorkerDied)
        self.assertEqual(session.error.exit_code, -signal.SIGKILL)
        report = self.assertGone(session, adapter.State.FAILED)
        self.assertFalse(report.graceful)
        self.assertEqual(report.exit_code, -signal.SIGKILL)
        self.assertIs(session.state, adapter.State.FAILED)
        return report

    def test_worker_death_is_detected(self):
        session = adapter.EmulatorSession.probe()
        session.start()
        os.kill(session._proc.pid, signal.SIGKILL)
        with self.assertRaises(errors.WorkerDied) as caught:
            session.status()
        self.assertEqual(caught.exception.exit_code, -signal.SIGKILL)
        self.assertDied(session)

    def test_own_workspaces_ignore_other_sessions(self):
        """Review case: a second session beside the tests is not their leak."""
        own = OwnWorkspaces(self)
        foreign = Path(f"/tmp/{adapter.PREFIX}{uuid.uuid4().hex[:8]}")
        foreign.mkdir(mode=0o700)  # as another process would
        self.addCleanup(foreign.rmdir)
        session = adapter.EmulatorSession.probe()
        session.start()
        self.assertEqual(own.left(), [str(session._workspace)])  # a leak would show
        session.stop()
        self.assertEqual(own.left(), [])
        self.assertTrue(foreign.exists())

    def test_idle_worker_death_needs_no_request(self):
        session = adapter.EmulatorSession.probe()
        self.assertRaises(errors.InvalidState, session.check_worker)
        session.start()
        sent = session._next
        for _ in range(3):
            self.assertIsNone(session.check_worker())
        self.assertEqual(session._next, sent)  # a live worker hears nothing
        os.kill(session._proc.pid, signal.SIGKILL)
        until = time.monotonic() + 30
        with self.assertRaises(errors.WorkerDied):
            while time.monotonic() < until:
                session.check_worker()
                time.sleep(0.01)
        self.assertEqual(session._next, sent)
        self.assertDied(session)
        self.assertRaises(errors.InvalidState, session.check_worker)

    def test_stop_first_observes_worker_death(self):
        """Review case: kill, wait for the exit, then call stop() directly."""
        session = adapter.EmulatorSession.probe()
        session.start()
        os.kill(session._proc.pid, signal.SIGKILL)
        session._proc.wait(timeout=30)
        report = session.stop()
        self.assertIs(self.assertDied(session), report)
        self.assertTrue(report.workspace_removed)

    def test_stop_after_unreaped_death(self):
        """Killed but not yet reaped: stop() may still try to send."""
        session = adapter.EmulatorSession.probe()
        session.start()
        os.kill(session._proc.pid, signal.SIGKILL)
        session.stop()
        self.assertDied(session)

    def test_death_races_the_stop_request(self):
        """The worker dies while it holds the stop request, unanswered."""
        session = adapter.EmulatorSession.probe()
        session.start()
        pid = session._proc.pid
        os.kill(pid, signal.SIGSTOP)
        killer = threading.Timer(0.5, os.kill, (pid, signal.SIGKILL))
        killer.start()
        try:
            session.stop()
        finally:
            killer.join()
        self.assertDied(session)

    def test_explicit_cleanup_restores_descriptors(self):
        start, own = descriptors(), OwnWorkspaces(self)
        numbers = set()
        for _ in range(3):
            session = adapter.EmulatorSession.probe()
            session.start()
            numbers |= {session._cmd, session._reader.fd}
            res = session._resources
            self.assertTrue(session.stop().graceful)
            self.assertEqual(descriptors(), start)
        self.assertEqual(own.left(), [])
        # A repeated stop or owner release leaves reused numbers alone.
        opened = self.reuse(numbers)
        session.stop()
        res.close_all()
        res.reap()
        for fd in opened:
            os.fstat(fd)

    def test_fallback_cleanup_restores_descriptors(self):
        """Review case: drop the last reference to a started session."""
        start, own = descriptors(), OwnWorkspaces(self)
        numbers = set()

        def abandon():
            session = adapter.EmulatorSession.probe()
            session.start()
            numbers.update(session._resources.fds.values())
            return session._resources, session._proc, session._workspace

        for _ in range(3):
            res, proc, work = abandon()
            gc.collect()
            self.assertIsNotNone(proc.returncode)
            self.assertFalse(work.exists())
            self.assertEqual(res.fds, {})
            self.assertEqual(descriptors(), start)
        self.assertEqual(own.left(), [])
        opened = self.reuse(numbers)
        res.reap()
        for fd in opened:
            os.fstat(fd)

    def reuse(self, numbers):
        opened = []
        for _ in range(256):
            if numbers <= set(opened):
                break
            opened.append(os.open(os.devnull, os.O_RDONLY))
        for fd in opened:
            self.addCleanup(os.close, fd)
        self.assertLessEqual(numbers, set(opened))
        return opened

    def test_handshake_deadline_kills_worker(self):
        session = adapter.EmulatorSession.probe(adapter.Deadlines(handshake=0.001))
        with self.assertRaises(errors.DeadlineExceeded):
            session.start()
        self.assertGone(session, adapter.State.FAILED)

    def test_cancel_before_ready(self):
        session = adapter.EmulatorSession.probe()
        session.request_cancel()
        with self.assertRaises(errors.Cancelled):
            session.start()
        self.assertGone(session, adapter.State.STOPPED)


@unittest.skipUnless(STOCK, "P03 stock session requires local OS 1.13 via CYCLES_STOCK")
class StockSession(Lifecycle):
    @classmethod
    def setUpClass(cls):
        cls.source = Path(STOCK)
        cls.digest = hashlib.sha256(cls.source.read_bytes()).digest()

    def tearDown(self):
        self.assertEqual(hashlib.sha256(self.source.read_bytes()).digest(), self.digest)

    def test_real_session(self):
        steps = []
        own = OwnWorkspaces(self)
        with adapter.EmulatorSession(self.source) as session:
            ready = session.start(progress=steps.append)
            self.assertIs(session.state, adapter.State.READY)
            self.assertTrue(ready.mounted)
            self.assertEqual(ready.card, "ok")
            self.assertEqual({s.step for s in steps} & {"ladder", "settle"}, {"ladder", "settle"})
            info = session.diagnostics()
            self.assertEqual((info["device"], info["audio_rate"]), ("Model:Cycles", 48000))

            # Silence while idle, then nonzero left and right after a T1 strike.
            while session.pcm().frames:
                pass
            session.advance(900)
            idle = session.pcm()
            self.assertGreater(idle.frames, 0)
            self.assertEqual(idle.peaks(), [0, 0])
            session.press("T1")
            session.advance(120)
            session.release("T1")
            for _ in range(7):
                session.advance(100)
            pad = session.pcm()
            self.assertGreaterEqual(pad.frames, 48_000 * 800 // 1000)
            self.assertEqual(pad.start_frame, idle.start_frame + idle.frames)
            self.assertTrue(all(pad.peaks()), pad.peaks())

            # The display changes on a key and on an encoder.
            start = session.lcd()
            self.assertGreater(start.lit(), 0)
            session.press("MACHINE")
            session.advance(100)
            session.release("MACHINE")
            session.advance(300)
            machine = session.lcd()
            self.assertNotEqual(machine.data, start.data)
            self.assertGreater(machine.sequence, start.sequence)
            session.press("BACK")
            session.advance(100)
            session.release("BACK")
            session.advance(400)
            before_turn = session.lcd()
            session.turn("DECAY", 4)
            session.advance(300)
            self.assertNotEqual(session.lcd().data, before_turn.data)

            # Bounded requests on a live guest.
            with self.assertRaises(errors.LimitExceeded):
                session.advance(p.MAX_ADVANCE_MS + 1)
            with self.assertRaises(errors.InvalidArgument):
                session.press("NOPE")
            with self.assertRaises(errors.Unsupported):
                session.invoke("snapshot")
            # The input bound follows the panel queue across advances. Only
            # PAGE is used, so no untested key combination reaches the guest.
            for _ in range(p.MAX_PENDING_INPUTS // 2):
                session.press("PAGE")
                session.release("PAGE")
            with self.assertRaises(errors.LimitExceeded):
                session.press("PAGE")
            down = False
            for _ in range(20):
                session.advance(1)
                pending = session.status()["pending_inputs"]
                self.assertGreater(pending, 0)
                self.assertLessEqual(pending, p.MAX_PENDING_INPUTS)
                for _ in range(p.MAX_PENDING_INPUTS - pending):
                    (session.release if down else session.press)("PAGE")
                    down = not down
                with self.assertRaises(errors.LimitExceeded):
                    session.press("PLAY")
            # Leave PAGE wanted down with a full queue, then release it once.
            for _ in range(100):
                pending = session.status()["pending_inputs"]
                for _ in range(p.MAX_PENDING_INPUTS - pending):
                    (session.release if down else session.press)("PAGE")
                    down = not down
                if down and session.status()["pending_inputs"] == p.MAX_PENDING_INPUTS:
                    break
                session.advance(5)
            self.assertTrue(down)
            with self.assertRaises(errors.LimitExceeded):
                session.press("PLAY")
            full = p.MAX_PENDING_INPUTS + 1
            self.assertEqual(session.release("PAGE")["pending_inputs"], full)
            with self.assertRaises(errors.LimitExceeded):
                session.release("PAGE")
            for _ in range(20):
                if not session.status()["pending_inputs"]:
                    break
                session.advance(100)
            status = session.status()
            self.assertEqual(status["pending_inputs"], 0)
            self.assertFalse(status["halted"])
        report = self.assertGone(session, adapter.State.STOPPED)
        self.assertTrue(report.graceful)
        self.assertTrue(report.source_unchanged)
        self.assertTrue(report.copy_unchanged)
        self.assertEqual(own.left(), [])

    def test_cancel_during_boot(self):
        steps = []
        session = adapter.EmulatorSession(self.source)
        with self.assertRaises(errors.Cancelled):
            session.start(progress=steps.append, cancel=lambda: bool(steps))
        self.assertTrue(steps)
        report = self.assertGone(session, adapter.State.STOPPED)
        self.assertTrue(report.source_unchanged)
        self.assertTrue(report.copy_unchanged)

    def test_worker_death_during_boot(self):
        session = adapter.EmulatorSession(self.source)

        def kill(_progress):
            os.kill(session._proc.pid, signal.SIGKILL)

        with self.assertRaises(errors.WorkerDied):
            session.start(progress=kill)
        report = self.assertGone(session, adapter.State.FAILED)
        self.assertTrue(report.source_unchanged)


if __name__ == "__main__":
    unittest.main()
