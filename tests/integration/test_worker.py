"""P03 worker input bound and readiness rule, without firmware.

The bound tests drive the worker's real press, release, turn and status
operations into the pinned ``emu.modelboard.ModelPanel`` through the pinned
``Session`` input methods. They clock the panel the way the guest's scan
does, by reading column 0. They do not run a guest, so they show what the
panel holds, not what the firmware does with it. The opt-in StockSession in
test_session.py covers the live guest.

The pinned panel needs the P01 runtime's patched Unicorn. Under any other
interpreter, RuntimeRun runs this file again with that runtime, or skips
explicitly when it is absent.
"""

import base64
import contextlib
import importlib.util
import io
import subprocess
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
EMU = ROOT / ".cycles/digiemu"
PYTHON = EMU / ".venv/bin/python"
HAVE_EMU = importlib.util.find_spec("unicorn") is not None and (EMU / "emu").is_dir()

if HAVE_EMU:
    sys.path.insert(0, str(EMU))
    sys.path.insert(0, str(ROOT / "src/cycles_studio"))
    import worker  # noqa: E402
    from emu import (  # noqa: E402
        bootstrap,
        device,
        harness,
        longrun,
        modelboard,
        pit,
        session,
        snapshot,
    )
    from emu import panel as lcd_panel  # noqa: E402
    from emu.session import Session  # noqa: E402

    p = worker.p


def scan(session, frames):
    """Advance the panel's own frame clock by ``frames`` scans."""
    for _ in range(frames):
        session.model_panel.select = 0
        session.model_panel.on_data_read()


def queued(session):
    """-> every entry left in the panel's queues, encoder detents rounded up."""
    panel = session.model_panel
    changes = sum(map(len, panel._key_want.values())) + sum(map(len, panel._pad_want.values()))
    return changes + sum(-(-abs(t) // 2) for t in panel._turns)


@unittest.skipUnless(HAVE_EMU, "needs the P01 runtime; RuntimeRun runs this file with it")
class ExecutionModes(unittest.TestCase):
    def setUp(self):
        self.paths = SimpleNamespace(gui="snapshot", syx="stock")
        self.device = SimpleNamespace(ddr_bytes=256)
        self.machine = SimpleNamespace(uc=object())
        self.app = SimpleNamespace(m=self.machine, close=mock.Mock())

    def make_session(self, *_args, **_kwargs):
        longrun.build("snapshot", fast_idle=False)
        return self.app

    def test_build_override_is_scoped_to_bounded_idle_construction(self):
        for mode in ("baseline", "bounded-idle"):
            with (
                self.subTest(mode=mode),
                mock.patch.object(longrun, "build") as build,
                mock.patch.object(session, "Session", side_effect=self.make_session) as constructor,
                mock.patch.object(worker, "bound_idle_skip") as bound,
            ):
                self.assertIs(worker.open_session(self.paths, self.device, mode), self.app)
                self.assertIs(longrun.build, build)
                constructor.assert_called_once_with("snapshot", "stock", ddr=256)
                if mode == "bounded-idle":
                    build.assert_called_once_with(
                        "snapshot", fast_idle=True, idle_yield=worker.IDLE_YIELD
                    )
                    bound.assert_called_once_with(self.app, longrun)
                else:
                    build.assert_called_once_with("snapshot", fast_idle=False)
                    bound.assert_not_called()

    def test_constructor_and_idle_option_failures_leave_no_override(self):
        build = longrun.build
        with mock.patch.object(session, "Session", side_effect=RuntimeError):
            with self.assertRaises(RuntimeError):
                worker.open_session(self.paths, self.device, "bounded-idle")
        self.assertIs(longrun.build, build)
        with (
            mock.patch.object(session, "Session", return_value=self.app),
            mock.patch.object(worker, "bound_idle_skip", side_effect=RuntimeError),
            self.assertRaises(RuntimeError),
        ):
            worker.open_session(self.paths, self.device, "bounded-idle")
        self.app.close.assert_called_once()


@unittest.skipUnless(HAVE_EMU, "needs the P01 runtime; RuntimeRun runs this file with it")
class BoundedIdle(unittest.TestCase):
    def try_skip(self, current, *, budget=6, pending=0, redirected=False, changed=False):
        site = 0x1000
        stepper = SimpleNamespace(left=budget, blocks=123)
        uc = SimpleNamespace(
            reg_read=mock.Mock(return_value=site + 2 if redirected else site),
            mem_read=mock.Mock(return_value=b"\x4e\x71" if changed else b"\x60\xfe"),
        )
        spins = {"n": current + budget}
        session = SimpleNamespace(
            m=SimpleNamespace(uc=uc),
            stepper=True,
            strict=None,
            ev={"idle_spins": spins, "edma_tx": SimpleNamespace(pending=pending)},
            main_img=b"\x60\xfe",
        )
        upstream = SimpleNamespace(
            _fast_stepper=mock.Mock(return_value=stepper),
            db=SimpleNamespace(MAIN_LOAD=site, find_idle_spins=longrun.db.find_idle_spins),
        )
        worker.bound_idle_skip(session, upstream)
        stepper.idle_skip(budget)
        return spins["n"], stepper.left, stepper.blocks

    def test_credits_only_before_the_next_real_yield(self):
        period = worker.IDLE_YIELD
        self.assertEqual(self.try_skip(period - 10), (period - 4, 0, 129))
        self.assertEqual(self.try_skip(period - 3), (period - 1, 4, 125))
        self.assertEqual(self.try_skip(period - 1), (period - 1, 6, 123))
        self.assertEqual(self.try_skip(period), (period, 6, 123))
        self.assertEqual(self.try_skip(period + 1), (period + 7, 0, 129))

    def test_preserves_budget_if_interrupt_or_branch_is_not_idle(self):
        for condition in ({"pending": 1}, {"redirected": True}, {"changed": True}):
            with self.subTest(condition=condition):
                self.assertEqual(self.try_skip(20, **condition), (20, 6, 123))


@unittest.skipUnless(HAVE_EMU, "needs the P01 runtime; RuntimeRun runs this file with it")
class InputBound(unittest.TestCase):
    def setUp(self):
        dev = device.load(str(EMU / "devices/model-cycles.toml"))
        self.assertEqual(dev.encoder_counts, 1)
        s = Session.__new__(Session)  # only the input path, no machine
        s.device, s.model_panel = dev, modelboard.ModelPanel()
        s.inputs, s.ms, s.halted = [], 0.0, None
        self.s = s
        self.w = worker.Worker("stock", None, None, 8)
        self.w.session, self.w.device = s, dev

    def refused(self, call, *args):
        with self.assertRaises(worker.Refused) as caught:
            call(*args)
        self.assertEqual(caught.exception.code, "limit_exceeded")

    def pending(self):
        value = self.w.op_status()["pending_inputs"]
        self.assertEqual(value, queued(self.s))
        return value

    def fill(self, control="PAGE"):
        """Queue press/release pairs of ``control`` until refused. -> accepted."""
        accepted = 0
        down = is_held(self.s, control)
        while True:
            op = self.w.op_release if down else self.w.op_press
            try:
                op(control)
            except worker.Refused as exc:
                self.assertEqual(exc.code, "limit_exceeded")
                return accepted
            down = not down
            accepted += 1

    def test_queue_follows_work_across_scans(self):
        """Review case: 16 PAGE pairs, then ten panel scans."""
        for i in range(p.MAX_PENDING_INPUTS // 2):
            self.assertEqual(self.w.op_press("PAGE")["pending_inputs"], 2 * i + 1)
            self.assertEqual(self.w.op_release("PAGE")["pending_inputs"], 2 * i + 2)
        self.refused(self.w.op_press, "PAGE")
        scan(self.s, 10)
        self.assertEqual(self.pending(), 29)  # one key change per four frames
        # Only the three applied changes free room, however short the advance.
        for expected in (30, 31, 32):
            self.assertEqual(self.w.op_press("BACK")["pending_inputs"], expected)
        self.refused(self.w.op_press, "PLAY")
        self.refused(self.w.op_turn, 1, 1)

    def test_repeated_short_advances_stay_bounded(self):
        """Alternate a full batch and one scan (less than a 1 ms advance).

        Before the fix each advance reset the count, so this loop queued 32
        more changes per round. Now the queue never exceeds the limit plus
        one reserved release for each of the two controls in use.
        """
        accepted = self.fill()
        self.assertEqual(accepted, p.MAX_PENDING_INPUTS)
        for _ in range(400):
            scan(self.s, 1)
            accepted += self.fill("PAGE") + self.fill("T2")
            try:
                self.w.op_turn(3, 1)
                accepted += 1
            except worker.Refused:
                pass
            self.assertLessEqual(queued(self.s), p.MAX_PENDING_INPUTS + 2)
            self.assertGreater(self.pending(), 0)
        # 400 frames apply at most 100 key changes, 10 pad changes and 400
        # encoder transitions, so far fewer than 400 batches were accepted.
        self.assertLessEqual(accepted, p.MAX_PENDING_INPUTS + 2 + 100 + 10 + 200)

    def test_release_of_held_controls_under_load(self):
        # MACHINE and pad T1 are down in the panel itself.
        self.w.op_press("MACHINE")
        self.w.op_press("T1")
        scan(self.s, 1)
        self.assertEqual(self.pending(), 0)
        self.assertTrue(is_held(self.s, "MACHINE") and is_held(self.s, "T1"))
        # PLAY and STOP end on a queued press, so they are held as wanted.
        self.w.op_press("PLAY")
        for _ in range((p.MAX_PENDING_INPUTS - 1) // 2):
            self.w.op_press("STOP")
            self.w.op_release("STOP")
        self.w.op_press("STOP")
        self.assertEqual(self.pending(), p.MAX_PENDING_INPUTS)
        self.assertTrue(is_held(self.s, "PLAY") and is_held(self.s, "STOP"))
        self.refused(self.w.op_press, "MACHINE")
        self.refused(self.w.op_release, "BACK")  # not held, so no reserve
        held = ("MACHINE", "T1", "PLAY", "STOP")
        for control in held:
            before = self.pending()
            self.assertEqual(self.w.op_release(control)["pending_inputs"], before + 1)
        self.assertEqual(self.pending(), p.MAX_PENDING_INPUTS + len(held))
        self.assertLessEqual(self.pending(), p.MAX_QUEUED_INPUTS)
        # The reserve is used once per held control.
        for control in held:
            self.refused(self.w.op_release, control)
        # Recovery: the panel applies everything and input is accepted again.
        for _ in range(100):
            if not self.pending():
                break
            scan(self.s, 20)
        self.assertEqual(self.pending(), 0)
        panel = self.s.model_panel
        self.assertEqual(panel.keys, [0] * modelboard.KEY_COLUMNS)
        self.assertEqual(panel.pads, [0] * modelboard.PADS)
        self.assertEqual(self.w.op_press("PLAY")["pending_inputs"], 1)

    def test_encoder_detents_count(self):
        self.assertEqual(self.w.op_turn(1, p.MAX_DETENTS)["pending_inputs"], 16)
        self.assertEqual(self.w.op_turn(2, -p.MAX_DETENTS)["pending_inputs"], 32)
        self.refused(self.w.op_turn, 1, 1)
        self.refused(self.w.op_turn, 3, -1)
        self.refused(self.w.op_press, "PLAY")
        scan(self.s, 2)  # one Gray-code transition per encoder per frame
        self.assertEqual(self.pending(), 30)
        self.assertEqual(self.w.op_turn(3, 2)["pending_inputs"], 32)
        scan(self.s, 2 * p.MAX_DETENTS)
        self.assertEqual(self.pending(), 0)
        self.assertEqual(self.s.model_panel._turns, [0] * modelboard.ENCODERS)

    def test_profile_leds_are_live_scan_state(self):
        panel = self.s.model_panel
        self.assertEqual(self.w.op_leds(), {"lit": []})
        panel.led_rows[0] = 0xFE  # mapped PLAY
        panel.led_rows[1] = 0x3F  # mapped LFO, unmapped ID 15
        self.assertEqual(self.w.op_leds(), {"lit": [0, 14]})
        panel.led_rows[0] = 0xFF
        self.assertEqual(self.w.op_leds(), {"lit": [14]})

    def test_explicit_and_default_pad_velocity(self):
        panel = self.s.model_panel
        for control, channel, velocity in (("T1", 5, 1), ("T6", 0, 127), ("T3", 3, None)):
            self.assertEqual(self.w.op_press(control, velocity)["pending_inputs"], 1)
            scan(self.s, modelboard.PAD_FRAMES)
            expected = modelboard.pad_sample(velocity or Session.PAD_VELOCITY)
            self.assertEqual(panel.pads[channel], expected)
            self.assertEqual(self.w.op_release(control)["pending_inputs"], 1)
            scan(self.s, modelboard.PAD_FRAMES)
            self.assertEqual(panel.pads[channel], 0)
        with self.assertRaises(worker.Refused) as caught:
            self.w.op_press("PLAY", velocity=90)
        self.assertEqual(caught.exception.code, "invalid_argument")

    def test_single_command_limits_unchanged(self):
        self.assertEqual(self.w.op_turn(1, p.MAX_DETENTS)["pending_inputs"], p.MAX_DETENTS)
        with self.assertRaises(p.Violation):
            p.check_operation("turn", {"encoder": 1, "detents": p.MAX_DETENTS + 1})
        with self.assertRaises(p.Violation):
            p.check_operation("advance", {"ms": p.MAX_ADVANCE_MS + 1})
        self.assertEqual(p.MAX_PENDING_INPUTS, 32)

    def test_unknown_control_does_not_queue(self):
        with self.assertRaises(worker.Refused) as caught:
            self.w.op_press("NOPE")
        self.assertEqual(caught.exception.code, "invalid_argument")
        self.assertEqual(self.pending(), 0)


def is_held(session, control):
    code = next(c for c, label in session.device.labels.items() if label == control)
    return worker.PanelQueue(session).held(code)


@unittest.skipUnless(HAVE_EMU, "needs the P01 runtime; RuntimeRun runs this file with it")
class Readiness(unittest.TestCase):
    """Worker.await_ready on a Session whose run_ms is replaced by a scripted
    chunk. This checks the worker's control flow only, not a guest."""

    def session(self, halt_on):
        s = Session.__new__(Session)
        s.frames, s.pcm, s.inputs, s.ms, s.halted = [], bytearray(), [], 0.0, None
        frame = bytes([0x55]) * p.LCD_BYTES  # 4,096 lit pixels, a main-UI count
        chunks = []

        def run_ms(ms):
            chunks.append(ms)
            s.ms += ms
            s.frames.append((s.ms, frame))
            if len(chunks) >= halt_on:
                s.halted = "scripted halt"

        s.run_ms = run_ms
        w = worker.Worker("stock", None, None, 8)
        w.session = s
        return w

    def await_ready(self, w):
        return w.await_ready(bootstrap.SETTLE["min_lit"], lcd_panel.lit)

    def test_frame_and_halt_in_the_same_chunk_is_not_ready(self):
        with self.assertRaises(worker.Refused) as caught:
            self.await_ready(self.session(halt_on=1))
        self.assertEqual((caught.exception.code, caught.exception.step), ("boot_failed", "settle"))

    def test_running_guest_with_frame_is_ready(self):
        result = self.await_ready(self.session(halt_on=10**6))
        self.assertTrue(result["mounted"])
        self.assertEqual(result["frames"], 1)


@unittest.skipUnless(HAVE_EMU, "needs the P01 runtime; RuntimeRun runs this file with it")
class DebugReads(unittest.TestCase):
    """The worker's debug reads on the pinned engine with synthetic contents.

    No firmware runs here. The opt-in DebuggerStock covers a live guest."""

    PAGE = harness.PAGE if HAVE_EMU else 0

    def setUp(self):
        self.machine = harness.Machine()
        self.addCleanup(self.machine.close)
        self.machine.set_ddr(p.DEBUG_DDR_END - p.DEBUG_DDR_START)
        # As a checkpoint restore does. The pinned engine aborts when SR is
        # read before it was ever set. A worker has a session only after one.
        self.machine.uc.reg_write(dict(snapshot.REGS)["sr"], 0x2704)
        self.worker = self.make_worker()

    def make_worker(self, **options):
        options = {"debug": True} | options
        w = worker.Worker("stock", None, None, 8, **options)
        w.session = SimpleNamespace(m=self.machine, halted=None)
        return w

    def refused(self, code, call, *args):
        with self.assertRaises((worker.Refused, p.Violation)) as caught:
            call(*args)
        self.assertEqual(caught.exception.code, code)

    def state(self):
        m = self.machine
        return (
            [m.uc.reg_read(number) for _, number in snapshot.REGS],
            sorted(m.mapped),
            len(m.faults),
            dict(m.pending),
            [bytes(m.uc.mem_read(page, 4096)) for page in sorted(m.mapped)],
        )

    def test_registers_are_the_engines(self):
        expected = {}
        for value, (name, number) in enumerate(snapshot.REGS, start=0x1234_5600):
            expected[name] = 0x2704 if name == "sr" else value & ~1
            if name != "sr":
                self.machine.uc.reg_write(number, expected[name])
        self.assertEqual(self.worker.op_debug_registers(), expected)
        p.check_reply({"v": 1, "id": 1, "ok": True, "result": expected}, 1, "debug_registers", {})

    def test_only_mapped_canonical_pages(self):
        first, page = p.DEBUG_DDR_START, self.PAGE
        read = self.worker.op_debug_memory
        self.refused("invalid_argument", read, first, 16)  # nothing is mapped yet
        self.machine.ensure(first)
        self.machine.ensure(p.DEBUG_DDR_END - page)
        data = bytes(range(256))
        self.machine.uc.mem_write(first + page - 256, data)
        self.machine.uc.mem_write(p.DEBUG_DDR_END - 256, data)
        before = self.state()
        for address in (first + page - 256, p.DEBUG_DDR_END - 256):
            self.assertEqual(base64.b64decode(read(address, 256)["data"]), data)
        # One byte into the next, unmapped page refuses the whole request.
        self.refused("invalid_argument", read, first + page - 255, 256)
        self.refused("invalid_argument", read, first + page, 1)
        # The uncached alias, addresses around DDR, and the size limits.
        for address in (p.DEBUG_DDR_END, first - 1, 0, p.DEBUG_DDR_END - 255):
            self.refused("invalid_argument", read, address, 256)
        for size in (0, 257):
            self.refused("limit_exceeded", read, first, size)
        self.assertEqual(self.state(), before)

    def test_reads_between_compare_and_branch(self):
        """SR is computed lazily. Reading it must not change the next branch."""
        code = bytes.fromhex("7005 7200 5281 5380 66fa 4e71")  # count d0 down, d1 up
        start = p.DEBUG_DDR_START
        uc = self.machine.uc
        self.machine.ensure(start)
        uc.mem_write(start, code)

        def run(inspect):
            uc.reg_write(dict(snapshot.REGS)["sr"], 0x2700)
            seen, at = [], start
            for _ in range(5):
                uc.emu_start(at, start + 8)  # stop right before the branch
                if inspect:
                    for _ in range(3):
                        seen.append(self.worker.op_debug_registers())
                        self.worker.op_debug_memory(start, 64)
                uc.emu_start(start + 8, 0, count=1)
                at = self.worker.op_debug_registers()["pc"] if inspect else start + 4
            return seen, [uc.reg_read(number) for _, number in snapshot.REGS]

        seen, inspected = run(True)
        self.assertEqual([r["sr"] & 4 for r in seen[::3]], [0, 0, 0, 0, 4])
        self.assertTrue(all(seen[i] == seen[i + 1] == seen[i + 2] for i in range(0, 15, 3)))
        self.assertEqual(run(False)[1], inspected)
        self.assertEqual((inspected[0], inspected[1]), (0, 5))

    def test_halted_guest_can_be_read_but_not_advanced(self):
        self.machine.ensure(p.DEBUG_DDR_START)
        self.worker.session.halted = "scripted halt"
        self.assertEqual(set(self.worker.op_debug_registers()), set(p.DEBUG_REGISTERS))
        self.worker.op_debug_memory(p.DEBUG_DDR_START, 16)
        self.refused("guest_halted", self.worker.op_advance, 1)

    def test_halt_can_change_registers_without_time(self):
        """Review case: the pinned run loop credits nothing when PC becomes zero."""
        start = p.DEBUG_DDR_START
        self.machine.ensure(start)
        self.machine.uc.mem_write(start, bytes.fromhex("7e05 4ef8 0000"))  # set d7, jump to 0
        s = Session.__new__(Session)
        s.m, s.pc, s.ips, s.stepper, s.sources = self.machine, start, 64_000_000, False, ()
        s.pits = pit.Pits(self.machine, channels=())
        s.strict = s.halted = s._latched = None
        s.ms, s._t0, s._raw = 0.0, 0, bytearray()
        self.worker.session = s
        before = self.worker.op_debug_registers()
        s.run_ms(1)
        after = self.worker.op_debug_registers()
        self.assertTrue(s.halted.startswith("pc zero"))
        self.assertEqual(s.ms, 0.0)
        self.assertEqual((before["d7"], after["d7"], after["pc"]), (0, 5, 0))

    def test_needs_opt_in_session_and_geometry(self):
        self.machine.ensure(p.DEBUG_DDR_START)
        for options in ({"debug": False}, {"persistent": True}, {"execution": "bounded-idle"}):
            w = self.make_worker(**options)
            with self.subTest(options=options):
                self.refused("unsupported", w.op_debug_registers)
                self.refused("unsupported", w.op_debug_memory, p.DEBUG_DDR_START, 1)
        self.worker.session = None
        self.refused("invalid_state", self.worker.op_debug_registers)
        self.refused("invalid_state", self.worker.op_debug_memory, p.DEBUG_DDR_START, 1)
        w = self.make_worker()
        self.machine.ddr = None
        self.refused("unsupported", w.op_debug_memory, p.DEBUG_DDR_START, 1)

    def test_failed_read_is_not_logged(self):
        frames = [p.request(1, "debug_registers", {})]
        sent, log = [], io.StringIO()
        self.worker.send = sent.append
        self.worker.op_debug_registers = mock.Mock(side_effect=RuntimeError("guest value"))
        with (
            mock.patch.object(p, "read_frame", side_effect=lambda *_: frames.pop(0)),
            contextlib.redirect_stderr(log),
        ):
            self.worker.serve()
        self.assertEqual(sent[-1], {"id": 1, "ok": False, "error": {"code": "internal"}})
        self.assertEqual(log.getvalue(), "")


@unittest.skipIf(HAVE_EMU, "already running under a runtime with the pinned panel")
@unittest.skipUnless(PYTHON.is_file(), "P01 runtime absent, run setup.py")
class RuntimeRun(unittest.TestCase):
    def test_under_p01_runtime(self):
        run = subprocess.run(
            [str(PYTHON), "-IBu", str(Path(__file__).resolve())],
            cwd=ROOT,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=600,
        )
        output = run.stdout + run.stderr
        self.assertEqual(run.returncode, 0, output)
        count = unittest.defaultTestLoader.loadTestsFromModule(
            sys.modules[__name__]
        ).countTestCases()
        self.assertIn(f"Ran {count} tests", output)
        self.assertIn("OK (skipped=1)", output)  # only RuntimeRun itself


if __name__ == "__main__":
    unittest.main()
