"""Debugger window tests. Only the explicitly opted-in cases start a stock guest.

The stock cases compare guest values and report only whether they match. Their
messages never contain a register, an address or guest bytes.
"""

import hashlib
import os
import signal
import sys
import threading
import time
import unittest
from dataclasses import replace
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "src"), str(ROOT)]

from cycles_studio import adapter, errors  # noqa: E402
from cycles_studio import protocol as p  # noqa: E402
from cycles_studio.adapter import Advance, EmulatorSession, State  # noqa: E402
from tests.integration.test_desktop import HAVE_QT, DesktopCase, FakeSession  # noqa: E402
from tests.own_workspaces import OwnWorkspaces  # noqa: E402

if HAVE_QT:
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication, QLabel

    from cycles_studio import debugger
    from cycles_studio.debugger import Debugger, Reading

STOCK = os.environ.get("CYCLES_STOCK")
VERIFY = os.environ.get("CYCLES_VERIFY_DEBUGGER") == "1"
A7 = 0x47FF_FF00
MAPPED = range(0x4000_0000, 0x4010_0000), range(0x47F0_0000, 0x4800_0000)


class FakeDebugSession(FakeSession):
    """Scripted session with synthetic registers and memory."""

    def __init__(
        self,
        path,
        *,
        halt_at=None,
        fail=None,
        a7=A7,
        mark=0,
        removed=True,
        late=None,
        frozen=False,
        **options,
    ):
        super().__init__(path, **options)
        self.halt_at, self.fail, self.a7, self.mark = halt_at, fail, a7, mark
        self.removed = removed
        self.late = late  # the registers after any advance
        self.frozen = frozen  # a halt that credits no time
        self.checks = 0
        self.dead = threading.Event()
        self.slices = []

    def _fail(self, error):
        self.state, self.error = State.FAILED, error
        raise error

    def advance(self, ms):
        self._call("advance", ms)
        if self.fail is not None:
            self._fail(self.fail)
        super().advance(ms)
        self.slices.append(ms)
        halted = self.frozen or (self.halt_at is not None and self.ms >= self.halt_at)
        return Advance(0 if self.frozen else self.ms, 1, 0, halted)

    def check_worker(self):
        assert self.owner == threading.get_ident()
        self.checks += 1
        if self.dead.is_set():
            self._fail(errors.WorkerDied("secret"))

    def debug_registers(self):
        self._call("registers")
        if self.ms and self.late is not None:
            return self.late
        return dict.fromkeys(p.DEBUG_REGISTERS, 0x11) | {
            "d0": self.ms,
            "d7": self.mark,
            "a7": self.a7,
            "sr": 0x2704,
        }

    def debug_memory(self, address, size):
        self._call("memory", address, size)
        if not any(address in pages and address + size <= pages.stop for pages in MAPPED):
            raise errors.InvalidArgument()
        return bytes((address + i) & 0xFF for i in range(size))

    def stop(self):
        failed = self.state is State.FAILED
        report = replace(super().stop(), workspace_removed=self.removed)
        if failed:
            self.state = State.FAILED
        return report


class ProbeDebugSession(FakeDebugSession):
    """Synthetic guest values on a real confined worker process and workspace."""

    def __init__(self, path, **options):
        super().__init__(path, **options)
        self.probe = EmulatorSession.probe()

    def start(self, progress, cancel):
        self.probe.start()
        return super().start(progress, cancel)

    def check_worker(self):
        self.checks += 1
        try:
            self.probe.check_worker()
        except errors.StudioError as exc:
            self._fail(exc)

    def stop(self):
        report = self.probe.stop()
        self.state, self.error = self.probe.state, self.probe.error
        return report

    def kill(self):
        self.probe._proc.kill()


class DebuggerCase(DesktopCase):
    def use_debugger(self, factory):
        self.window = Debugger(firmware=STOCK or "stock.zip", factory=factory)
        self.window.show()
        self.addCleanup(self.close_debugger)
        return self.window

    def close_debugger(self):
        self.window.close()
        self.until(lambda: self.window.session is None and not self.window.isVisible(), seconds=90)

    def reach(self, phase, seconds=5):
        self.until(lambda: self.window.phase in (phase, "ended"), seconds)
        # Show the status only for a wrong phase. It holds no guest value then.
        self.assertTrue(self.window.phase == phase, f"debugger did not become {phase}")

    def click(self, button):
        QTest.mouseClick(button, Qt.MouseButton.LeftButton)

    def blank(self):
        """No guest value is left in the window."""
        w = self.window
        texts = [label.text().strip() for label in w.values.values()]
        texts += [w.sr.text(), w.stack.text(), w.memory.text()]
        return set(texts) == {"—"} and w.last is None and w.stack_address is None


class DebuggerOffscreen(DebuggerCase):
    def use_fake(self, *scripts, **options):
        """One script of options for each session the window starts."""
        self.sessions, pending = [], list(scripts) or [options]

        def factory(path, *, debug, deadlines):
            self.assertIs(debug, True)
            guest = FakeDebugSession(path, **pending.pop(0))
            self.sessions.append(guest)
            return guest

        return self.use_debugger(factory)

    def begin(self, *scripts, **options):
        window = self.use_fake(*scripts, **options)
        self.click(window.start_button)
        self.reach("paused")
        return window

    def test_nothing_starts_without_the_button(self):
        window = self.use_fake()
        QTest.qWait(50)
        self.assertEqual(self.sessions, [])
        self.assertTrue(self.blank())
        self.assertTrue(window.start_button.isEnabled())
        for widget in (window.run_button, window.pause_button, window.advance_button):
            self.assertFalse(widget.isEnabled())
        self.assertFalse(window.read_button.isEnabled() or window.stack_button.isEnabled())

    def test_registers_change_marks_and_stack(self):
        window = self.begin(mark=0xDEADBEEF)
        self.assertEqual(window.values["d7"].text(), "  DEADBEEF")
        self.assertEqual(window.values["sr"].text(), "  2704")
        self.assertEqual(window.sr.text(), "Supervisor · interrupt level 7 · flags ––Z––")
        self.assertFalse(any(v.property("changed") for v in window.values.values()))
        self.assertEqual(window.stack.text().splitlines()[1], "+04  47FFFF04  04050607")
        self.assertEqual(len(window.stack.text().splitlines()), 16)
        window.ms.setValue(45)
        self.click(window.advance_button)
        self.until(lambda: window.phase == "paused")
        self.assertEqual(self.sessions[0].slices, [20, 20, 5])
        changed = [name for name, v in window.values.items() if v.property("changed")]
        self.assertEqual(changed, ["d0"])
        self.assertEqual(window.values["d0"].text(), "• 0000002D")
        self.assertIn("45.000 emulated ms", window.status.text())
        self.click(window.read_button)  # nothing ran, so the marks stay
        self.until(window.read_button.isEnabled)
        self.assertEqual([n for n, v in window.values.items() if v.property("changed")], ["d0"])

    def test_memory_view_and_refusals(self):
        window = self.begin()
        guest = self.sessions[0]
        window.address.setText("0x40000040")
        window.length.setValue(20)
        QTest.keyClick(window.address, Qt.Key.Key_Return)
        self.until(lambda: window.memory.text().startswith("40000040"))
        lines = window.memory.text().splitlines()
        self.assertEqual(
            lines[0], "40000040  " + bytes(range(64, 80)).hex(" ").upper() + "  @ABCDEFGHIJKLMNO"
        )
        self.assertEqual(lines[1], "40000050  50 51 52 53" + " " * 38 + "PQRS")
        self.assertEqual(debugger.dump_text(0, b"\x00\x7f\xff A")[-5:], "... A")
        reads = len(guest.calls)
        for text in ("3FFFFFFF", "48000000", "47FFFFF0", "0"):
            window.address.setText(text)
            self.click(window.read_button)
            self.assertIn("Outside canonical DDR", window.memory.text())
        for text in ("", "0x"):
            window.address.setText(text)
            self.click(window.read_button)
            self.assertIn("hexadecimal address", window.memory.text())
        self.assertEqual(len(guest.calls), reads)  # none of these reached the session
        window.address.setText("42000000")
        self.click(window.read_button)
        self.until(lambda: "not mapped" in window.memory.text())
        self.assertEqual(window.phase, "paused")  # a refusal does not end the session
        window.length.setValue(16)
        self.click(window.stack_button)
        self.until(lambda: window.memory.text().startswith(f"{A7:08X}"))
        self.assertEqual(window.address.text(), "42000000")  # A7 is never put in the field
        self.assertEqual(window.length.maximum(), p.MAX_DEBUG_BYTES)
        self.click(window.advance_button)
        self.assertEqual(window.memory.text(), "—")

    def test_stack_outside_ddr(self):
        for a7 in (0x8000_0000, 0x4200_0000):
            with self.subTest(a7=a7):
                window = self.begin(a7=a7)
                self.assertEqual(window.stack.text(), "A7 is outside mapped DDR.")
                self.assertFalse(window.stack_button.isEnabled())
                self.close_debugger()
        window = self.begin(a7=p.DEBUG_DDR_END - 8)
        self.assertEqual(len(window.stack.text().splitlines()), 2)

    def test_run_pause_and_continue(self):
        window = self.begin()
        guest = self.sessions[0]
        for _ in range(2):
            self.click(window.run_button)
            before = guest.ms
            self.until(lambda start=before: guest.ms > start + 320)
            self.assertEqual(window.phase, "running")
            self.assertIn("Running", window.status.text())  # samples arrive while running
            for widget in (window.run_button, window.advance_button, window.read_button):
                self.assertFalse(widget.isEnabled())
            self.click(window.pause_button)
            self.reach("paused")
            stopped = guest.ms
            QTest.qWait(80)
            self.assertEqual(guest.ms, stopped)
        self.assertEqual(set(guest.slices), {debugger.SLICE_MS})

    def test_run_is_paced_to_real_time(self):
        window = self.begin()
        started = time.monotonic()
        window.ms.setValue(300)
        self.click(window.advance_button)
        self.until(lambda: window.phase == "paused")
        self.assertGreaterEqual(time.monotonic() - started, 0.25)

    def test_halted_guest_stays_readable(self):
        window = self.begin(halt_at=40)
        self.click(window.run_button)
        self.reach("halted")
        self.assertIn("Guest halted", window.status.text())
        self.assertFalse(window.run_button.isEnabled() or window.advance_button.isEnabled())
        self.click(window.read_button)
        self.until(lambda: window.memory.text().startswith("40000000"))
        self.assertEqual(window.phase, "halted")
        self.click(window.stop_button)
        self.reach("ended")
        self.assertTrue(self.blank())

    def labels(self, *names):
        return [self.window.values[name].text() for name in names]

    def marked(self):
        return {name for name, v in self.window.values.items() if v.property("changed")}

    def test_registers_that_change_while_time_stands(self):
        late = dict.fromkeys(p.DEBUG_REGISTERS, 0x11) | {
            "d0": 0,
            "d7": 5,
            "a7": A7 - 0x40,
            "pc": 0,
            "sr": 0x2000,
        }
        window = self.begin(frozen=True, late=late)
        self.assertEqual(self.labels("d7", "a7"), ["  00000000", f"  {A7:08X}"])
        self.click(window.advance_button)
        self.reach("halted")
        self.assertIn("0.000 emulated ms", window.status.text())

        def consistent():
            self.assertEqual(
                self.labels("d7", "a7", "pc", "sr", "d1"),
                ["• 00000005", f"• {A7 - 0x40:08X}", "• 00000000", "• 2000", "  00000011"],
            )
            self.assertEqual(self.marked(), {"d7", "a7", "pc", "sr"})
            self.assertEqual(window.sr.text(), "Supervisor · interrupt level 0 · flags –––––")
            self.assertTrue(window.stack.text().startswith(f"+00  {A7 - 0x40:08X}  C0C1C2C3"))

        consistent()
        self.click(window.read_button)  # the same data again keeps the marks
        self.until(lambda: window.memory.text().startswith("40000000"))
        consistent()
        self.click(window.stack_button)
        self.until(lambda: window.memory.text().startswith(f"{A7 - 0x40:08X}"))
        consistent()

    def test_worker_death_at_rest_needs_no_command(self):
        for phase, options in (("paused", {}), ("halted", {"halt_at": 20})):
            with self.subTest(phase=phase):
                window = self.begin(options, {})
                if phase == "halted":
                    self.click(window.run_button)
                    self.reach("halted")
                guest = self.sessions[0]
                calls = list(guest.calls)
                self.until(lambda start=guest.checks, g=guest: g.checks > start + 2)
                self.assertEqual(guest.calls, calls)  # a quiet pause asks for nothing
                self.assertEqual(window.phase, phase)
                guest.dead.set()
                self.reach("ended")
                self.assertIn("exited unexpectedly", window.status.text())
                self.assertTrue(self.blank())
                self.assertEqual(guest.calls, [*calls, ("stop",)])
                self.click(window.start_button)
                self.reach("paused")
                self.close_debugger()

    @unittest.skipUnless(adapter.PYTHON.is_file(), "P01 runtime absent, run setup.py")
    def test_real_process_death_at_rest(self):
        """A real worker process and folder, with synthetic guest values."""
        own = OwnWorkspaces(self)
        guests = []

        def factory(path, **_options):
            guests.append(ProbeDebugSession(path))
            return guests[-1]

        window = self.use_debugger(factory)
        self.click(window.start_button)
        self.reach("paused", seconds=30)
        self.assertEqual(len(own.left()), 1)
        guests[0].kill()
        self.reach("ended")
        self.assertIn("exited unexpectedly", window.status.text())
        self.assertTrue(self.blank())
        self.assertEqual(own.left(), [])
        self.click(window.start_button)
        self.reach("paused", seconds=30)
        self.assertEqual(len(own.created), 2)
        self.click(window.stop_button)
        self.reach("ended")
        self.assertEqual(window.status.text(), "Session ended.")
        self.assertEqual(own.left(), [])

    @unittest.skipUnless(adapter.PYTHON.is_file(), "P01 runtime absent, run setup.py")
    def test_death_meets_end_session_and_close(self):
        own = OwnWorkspaces(self)
        remove = adapter.shutil.rmtree
        removed, entered, go = [], threading.Event(), threading.Event()
        self.addCleanup(go.set)

        def rmtree(path, *args, **options):
            removed.append(str(path))
            entered.set()
            go.wait(10)
            return remove(path, *args, **options)

        for order in ("cleanup first", "end first", "close first"):
            with self.subTest(order=order), mock.patch.object(adapter.shutil, "rmtree", rmtree):
                removed.clear()
                entered.clear()
                go.clear()
                guests = []

                def factory(path, guests=guests, **_options):
                    guests.append(ProbeDebugSession(path))
                    return guests[-1]

                window = self.use_debugger(factory)
                self.click(window.start_button)
                self.reach("paused", seconds=30)
                if order == "cleanup first":
                    guests[0].kill()
                    self.until(entered.is_set)
                    self.click(window.stop_button)  # while the folder is being removed
                elif order == "end first":
                    self.click(window.stop_button)
                    guests[0].kill()
                else:
                    guests[0].kill()
                    window.close()
                self.assertTrue(self.blank())
                go.set()
                self.until(lambda w=window: w.session is None, seconds=30)
                self.assertTrue(self.blank())
                self.assertEqual(removed, own.created[-1:])  # once
                self.assertEqual(own.left(), [])
                if order == "cleanup first":
                    self.assertIn("exited unexpectedly", window.status.text())
                self.close_debugger()

    def test_failures_end_clean(self):
        for error, label in (
            (errors.WorkerDied("secret"), "exited unexpectedly"),
            (errors.DeadlineExceeded("secret"), "timed out"),
            (errors.ProtocolError("secret"), "session failed"),
            (RuntimeError("secret"), "session failed"),
        ):
            with self.subTest(error=type(error).__name__):
                window = self.begin(fail=error)
                self.click(window.run_button)
                self.reach("ended")
                self.assertIn(label, window.status.text())
                self.assertNotIn("secret", window.status.text())
                self.assertTrue(self.blank())
                self.assertEqual(self.sessions[0].calls[-1], ("stop",))
                self.assertTrue(window.start_button.isEnabled())
                self.close_debugger()
        for options in ({"integrity": False}, {"removed": False}):
            with self.subTest(options=options):
                window = self.begin(**options)
                self.click(window.stop_button)
                self.reach("ended")
                self.assertIn("⚠", window.status.text())
                self.close_debugger()

    def test_new_session_shows_nothing_old(self):
        window = self.begin({"mark": 0xAAAA}, {"mark": 0xBBBB, "boot": threading.Event()})
        first = window.session
        old = Reading(1.0, self.sessions[0].__class__("x", mark=0xAAAA).debug_registers())
        self.click(window.read_button)
        self.until(lambda: window.memory.text().startswith("40000000"))
        self.click(window.stop_button)
        self.assertTrue(self.blank())  # at once, before the worker is gone
        window._receive(first, old)
        self.assertTrue(self.blank())
        self.reach("ended")
        self.click(window.start_button)
        self.until(lambda: len(self.sessions) == 2)
        window._receive(first, old)  # late, from the earlier session
        self.assertTrue(self.blank())
        self.sessions[1].boot.set()
        self.reach("paused")
        self.assertEqual(window.values["d7"].text(), "  0000BBBB")  # and not marked as changed
        self.assertEqual(window.memory.text(), "—")

    def test_cancel_and_close_during_boot(self):
        window = self.use_fake({"boot": threading.Event()}, {"boot": threading.Event()})
        self.click(window.start_button)
        self.until(lambda: "virtual hardware" in window.status.text())
        self.click(window.stop_button)
        self.reach("ended")
        self.assertEqual(window.status.text(), "Session ended.")
        self.click(window.start_button)
        self.until(lambda: len(self.sessions) == 2)
        window.close()
        self.until(lambda: not window.isVisible() and window.session is None)
        self.assertTrue(all(s.state is State.STOPPED for s in self.sessions))
        window.show()  # and it works again afterwards
        self.assertTrue(window.start_button.isEnabled())

    def test_slow_worker_never_blocks_the_window(self):
        flow = threading.Event()
        self.addCleanup(flow.set)
        window = self.begin(flow=flow)
        self.click(window.run_button)
        self.until(lambda: ("advance", debugger.SLICE_MS) in self.sessions[0].calls)
        started = time.monotonic()
        self.click(window.pause_button)
        window.close()
        self.assertLess(time.monotonic() - started, 0.5)
        self.assertTrue(window.isVisible())  # waits for the worker
        flow.set()
        self.until(lambda: not window.isVisible())
        self.assertIs(self.sessions[0].state, State.STOPPED)
        self.assertEqual(len(self.sessions[0].slices), 1)

    def test_values_stay_in_the_window(self):
        window = self.begin(mark=0xDEADBEEF)
        self.click(window.read_button)
        self.until(lambda: window.memory.text().startswith("40000000"))
        QApplication.clipboard().setText("before")
        for label in window.findChildren(QLabel):
            self.assertEqual(label.textInteractionFlags(), Qt.TextInteractionFlag.NoTextInteraction)
            QTest.keyClick(label, Qt.Key.Key_C, Qt.KeyboardModifier.ControlModifier)
        self.assertEqual(QApplication.clipboard().text(), "before")
        operations = {call[0] for call in self.sessions[0].calls}
        self.assertEqual(operations, {"start", "registers", "memory"})

    def test_closing_the_instrument_ends_the_debugger(self):
        window = self.use_window(lambda path: FakeSession(path))
        self.click(window.debugger_button)
        tool = window.debugger
        self.assertIs(window.open_debugger(), tool)
        guests = []

        def factory(path, **_options):
            guests.append(FakeDebugSession(path))
            return guests[0]

        tool.factory = factory
        tool.select("stock.zip")
        self.click(tool.start_button)
        self.until(lambda: tool.phase == "paused")
        self.assertEqual(window.view.phase, "idle")  # separate from the instrument's session
        window.close()
        self.assertTrue(window.isVisible())
        self.until(lambda: not window.isVisible())
        self.assertIsNone(tool.session)
        self.assertIs(guests[0].state, State.STOPPED)


@unittest.skipUnless(STOCK and VERIFY, "set CYCLES_STOCK and CYCLES_VERIFY_DEBUGGER=1")
class DebuggerStock(DebuggerCase):
    def setUp(self):
        self.digest = hashlib.sha256(Path(STOCK).read_bytes()).digest()
        self.own = OwnWorkspaces(self)
        self.addCleanup(self.check_cleanup)  # runs after the window has closed

    def check_cleanup(self):
        self.assertTrue(hashlib.sha256(Path(STOCK).read_bytes()).digest() == self.digest)
        self.assertTrue(self.own.created)
        self.assertEqual(self.own.left(), [])

    def same(self, left, right, what):
        self.assertTrue(left == right, f"{what} differ")

    def play(self, inspect):
        """One fixed schedule. -> a digest of the guest after each part."""
        marks = []
        with EmulatorSession(STOCK, debug=True) as session:
            session.start()
            for control, held in (("T1", 60), ("MACHINE", 60), ("BACK", 60), ("PLAY", 60)):
                session.press(control)
                for ms in (held, None, 150, 40):
                    if ms is None:
                        session.release(control)
                    else:
                        session.advance(ms)
                    if inspect:
                        self.inspect(session)
                registers = session.debug_registers()
                stack = session.debug_memory(registers["a7"], 64)
                state = registers, stack, session.lcd(), session.pcm(), session.status()
                marks.append(hashlib.sha256(repr(state).encode()).hexdigest())
        self.assertTrue(session.stop().graceful)
        return marks

    def inspect(self, session):
        """Every kind of read and refusal."""
        first = session.debug_registers()
        self.same(set(first), set(p.DEBUG_REGISTERS), "register names")
        top = first["a7"]
        self.assertTrue(p.DEBUG_DDR_START <= top < p.DEBUG_DDR_END, "A7 is outside DDR")
        size = min(256, p.DEBUG_DDR_END - top)
        stack = session.debug_memory(top, size)
        self.same(len(stack), size, "stack lengths")
        mapped = refused = 0
        for page in range(p.DEBUG_DDR_START, p.DEBUG_DDR_END, 0x10_0000):
            try:
                session.debug_memory(page, 256)
                mapped += 1
            except errors.InvalidArgument:
                refused += 1
        self.assertTrue(mapped and refused, "expected mapped and unmapped pages")
        for address, length, error in (
            (p.DEBUG_DDR_END, 1, errors.InvalidArgument),
            (p.DEBUG_DDR_START - 1, 1, errors.InvalidArgument),
            (p.DEBUG_DDR_START, 257, errors.LimitExceeded),
        ):
            with self.assertRaises(error):
                session.debug_memory(address, length)
        again = []
        for page in range(p.DEBUG_DDR_START, p.DEBUG_DDR_END, 0x10_0000):
            try:
                session.debug_memory(page, 256)
                again.append(page)
            except errors.InvalidArgument:
                pass
        self.same(len(again), mapped, "mapped pages after refusals")  # a refusal maps nothing
        self.same(session.debug_registers(), first, "registers without an advance")
        self.same(session.debug_memory(top, size), stack, "stack bytes without an advance")

    def test_inspection_leaves_the_guest_unchanged(self):
        plain, inspected = self.play(False), self.play(True)
        self.assertEqual(len(set(plain)), len(plain))  # the guest did move on
        self.same(plain, inspected, "runs with and without inspection")

    def test_needs_opt_in(self):
        with EmulatorSession(STOCK) as session:
            session.start()
            session._debug = True  # bypass the parent, so the worker must refuse
            self.assertRaises(errors.Unsupported, session.debug_registers)
            self.assertRaises(errors.Unsupported, session.debug_memory, p.DEBUG_DDR_START, 1)
            self.assertFalse(session.advance(5).halted)

    def test_window(self):
        sessions = []

        def factory(*args, **options):
            sessions.append(EmulatorSession(*args, **options))
            return sessions[-1]

        window = self.use_debugger(factory)
        self.click(window.start_button)
        self.reach("paused", seconds=600)
        self.assertFalse(self.blank())
        self.click(window.stack_button)
        self.until(lambda: window.memory.text() not in ("—", "Reading…"), seconds=30)
        self.assertFalse("⚠" in window.memory.text(), "the stack was not readable")
        self.click(window.run_button)
        self.until(lambda: "Running ·" in window.status.text(), seconds=30)
        started = time.monotonic()
        self.click(window.pause_button)
        self.reach("paused", seconds=30)
        self.assertLess(time.monotonic() - started, 5)
        before = sessions[0].status()["emulated_ms"]
        self.click(window.advance_button)
        self.until(lambda: window.phase == "paused", seconds=30)
        self.assertTrue(sessions[0].status()["emulated_ms"] > before)
        self.click(window.stop_button)
        self.reach("ended", seconds=60)
        self.assertEqual(window.status.text(), "Session ended.")
        self.assertTrue(self.blank())
        self.assertTrue(sessions[0].stop().graceful)

        # A worker killed while it runs, in the same window.
        self.click(window.start_button)
        self.reach("paused", seconds=600)
        self.click(window.run_button)
        os.kill(sessions[1]._proc.pid, signal.SIGKILL)
        self.reach("ended", seconds=60)
        self.assertIn("exited unexpectedly", window.status.text())
        self.assertTrue(self.blank())
        self.assertIsInstance(sessions[1].error, errors.WorkerDied)

    def test_worker_death_at_rest(self):
        sessions = []

        def factory(*args, **options):
            sessions.append(EmulatorSession(*args, **options))
            return sessions[-1]

        window = self.use_debugger(factory)
        self.click(window.start_button)
        self.reach("paused", seconds=600)
        sent = sessions[0]._next
        QTest.qWait(2000)
        self.assertEqual(sessions[0]._next, sent)  # the pause sent the guest nothing
        self.assertEqual(window.phase, "paused")
        sessions[0]._proc.kill()
        self.reach("ended", seconds=30)  # nobody touched the window
        self.assertIn("exited unexpectedly", window.status.text())
        self.assertTrue(self.blank())
        self.assertEqual(self.own.left(), [])
        self.assertIsInstance(sessions[0].error, errors.WorkerDied)
        self.click(window.start_button)
        self.reach("paused", seconds=600)
        self.assertFalse(self.blank())
        sessions[1]._proc.kill()
        self.click(window.stop_button)  # both at once
        self.reach("ended", seconds=60)
        self.assertTrue(self.blank())
        self.assertEqual(self.own.left(), [])

    def test_hung_worker_and_cancelled_boot(self):
        sessions = []

        def factory(*args, **options):
            sessions.append(EmulatorSession(*args, **options))
            return sessions[-1]

        with mock.patch.object(debugger, "DEADLINES", adapter.Deadlines(command=3, stop=3)):
            window = self.use_debugger(factory)
            self.click(window.start_button)
            self.reach("paused", seconds=600)
            os.kill(sessions[0]._proc.pid, signal.SIGSTOP)
            self.click(window.run_button)
            self.reach("ended", seconds=60)
            self.assertIn("timed out", window.status.text())
            self.assertTrue(self.blank())
            self.click(window.start_button)
            self.until(lambda: "virtual hardware" in window.status.text(), seconds=120)
            window.close()
            self.until(lambda: not window.isVisible(), seconds=60)
            self.assertIs(sessions[1].state, State.STOPPED)


if __name__ == "__main__":
    unittest.main()
