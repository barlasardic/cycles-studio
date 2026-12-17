"""Firmware-free checks of the P03 protocol and adapter. No worker is started."""

import base64
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "src"), str(ROOT)]

from cycles_studio import adapter, errors  # noqa: E402
from cycles_studio import protocol as p  # noqa: E402
from scripts.stock import NAME, SIZE  # noqa: E402
from tests.own_workspaces import OwnWorkspaces  # noqa: E402


def descriptors():
    return len(os.listdir("/proc/self/fd"))


def reuse(numbers, test):
    """Open /dev/null until every number in ``numbers`` is in use again.

    -> the new descriptors. Fails the test if a number was not reused, so a
    later check that they are still open is meaningful.
    """
    opened = []
    for _ in range(256):
        if set(numbers) <= set(opened):
            break
        opened.append(os.open(os.devnull, os.O_RDONLY))
    for fd in opened:
        test.addCleanup(os.close, fd)
    test.assertLessEqual(set(numbers), set(opened))
    return opened


def pipe(test, *keep):
    """-> (read, write). Closes both at cleanup except the indices in ``keep``."""
    fds = os.pipe()
    for i, fd in enumerate(fds):
        if i not in keep:
            test.addCleanup(os.close, fd)
    return fds


class FramingTests(unittest.TestCase):
    def test_round_trip(self):
        r, w = pipe(self)
        message = p.request(7, "advance", {"ms": 250})
        p.write_frame(w, message, p.MAX_REQUEST)
        self.assertEqual(p.read_frame(r, p.MAX_REQUEST), message)

    def test_oversized_frame_rejected_before_body(self):
        r, w = pipe(self)
        os.write(w, p.HEADER.pack(p.MAX_REQUEST + 1))
        with self.assertRaises(p.Violation) as caught:
            p.read_frame(r, p.MAX_REQUEST)
        self.assertEqual(caught.exception.code, "limit_exceeded")
        with self.assertRaises(p.Violation):
            p.encode({"v": 1, "pad": "x" * p.MAX_REQUEST}, p.MAX_REQUEST)

    def test_parent_reader_version_deadline_and_eof(self):
        r, w = pipe(self, 1)
        reader = p.Reader(r, p.MAX_REPLY)
        os.write(w, p.encode({"v": 2, "event": "hello"}, p.MAX_REPLY))
        with self.assertRaises(p.Violation) as caught:
            reader.read(time.monotonic() + 5)
        self.assertEqual(caught.exception.code, "protocol_version")
        until = time.monotonic() + 0.05
        with self.assertRaises(p.Expired):
            for _ in range(1000):  # None after each quiet slice, Expired at the deadline
                self.assertIsNone(reader.read(until, slice_s=0.01))
        os.write(w, p.HEADER.pack(p.MAX_REPLY + 1))
        with self.assertRaises(p.Violation):
            reader.read(time.monotonic() + 5)
        os.close(w)
        reader.buffer.clear()
        with self.assertRaises(p.Closed):
            reader.read(time.monotonic() + 5)

    def test_malformed_json(self):
        for body in (b"[1]", b"{", b'{"v":1,"v":1}', b'{"v":NaN}', b"\xff"):
            with self.subTest(body=body), self.assertRaises(p.Violation):
                p.check_version(p.decode(body))


class RequestTests(unittest.TestCase):
    def check(self, message, code):
        with self.assertRaises(p.Violation) as caught:
            p.check_request(message)
        self.assertEqual(caught.exception.code, code)

    def test_valid_requests(self):
        for op, args in (
            ("boot", {}),
            ("press", {"control": "T1"}),
            ("press", {"control": "T1", "velocity": 1}),
            ("press", {"control": "T6", "velocity": 127}),
            ("leds", {}),
            ("turn", {"encoder": "LEVEL/DATA", "detents": -3}),
            ("turn", {"encoder": 1, "detents": 16}),
            ("advance", {"ms": p.MAX_ADVANCE_MS}),
            ("pcm", {"max_frames": 1}),
        ):
            self.assertEqual(p.check_request(p.request(1, op, args)), (1, op, args))

    def test_unknown_version(self):
        for version in (0, 2, "1", True, None):
            self.check({"v": version, "id": 1, "op": "status", "args": {}}, "protocol_version")

    def test_invalid_commands(self):
        base = {"v": 1, "id": 1, "op": "status", "args": {}}
        self.check(dict(base, op="format_card"), "invalid_command")
        self.check(dict(base, op=["status"]), "invalid_command")
        self.check(dict(base, id=0), "invalid_command")
        self.check(dict(base, id=True), "invalid_command")
        self.check(dict(base, path="/etc"), "invalid_command")
        self.check(dict(base, args=[]), "invalid_argument")
        self.check(dict(base, args={"extra": 1}), "invalid_argument")

    def test_unsupported_operations_are_explicit(self):
        for op in p.UNSUPPORTED:
            self.check({"v": 1, "id": 1, "op": op, "args": {}}, "unsupported")

    def test_excessive_work(self):
        for op, args in (
            ("advance", {"ms": p.MAX_ADVANCE_MS + 1}),
            ("advance", {"ms": 0}),
            ("turn", {"encoder": 1, "detents": p.MAX_DETENTS + 1}),
            ("turn", {"encoder": 1, "detents": 0}),
            ("pcm", {"max_frames": p.MAX_PCM_FRAMES + 1}),
        ):
            with self.subTest(op=op, args=args):
                self.check({"v": 1, "id": 1, "op": op, "args": args}, "limit_exceeded")

    def test_bad_pad_velocity_and_led_arguments(self):
        for value in (None, True, 0, -1, 128, 3.5, "100", [], {}):
            args = {"control": "T1", "velocity": value}
            self.check(dict(v=1, id=1, op="press", args=args), "invalid_argument")
        self.check(dict(v=1, id=1, op="leds", args={"screen": True}), "invalid_argument")
        args = {"control": "T1", "velocity": 5}
        self.check(dict(v=1, id=1, op="release", args=args), "invalid_argument")

    def test_bad_arguments(self):
        for op, args in (
            ("advance", {"ms": True}),
            ("advance", {"ms": 1.5}),
            ("press", {"control": ""}),
            ("press", {"control": "X" * (p.MAX_NAME + 1)}),
            ("press", {"control": "T1\n"}),
            ("press", {"control": 33}),
            ("turn", {"encoder": 17, "detents": 1}),
        ):
            with self.subTest(op=op, args=args):
                self.check({"v": 1, "id": 1, "op": op, "args": args}, "invalid_argument")


class ReplyTests(unittest.TestCase):
    def reply(self, result, ident=3):
        return {"v": 1, "id": ident, "ok": True, "result": result}

    def test_valid_lcd_and_pcm(self):
        lcd = {"sequence": 4, "emulated_ms": 1.5, "data": base64.b64encode(bytes(1024)).decode()}
        self.assertEqual(p.check_reply(self.reply(lcd), 3, "lcd")["data"], bytes(1024))
        pcm = {"start_frame": 0, "dropped": 0, "data": base64.b64encode(bytes(8)).decode()}
        self.assertEqual(len(p.check_reply(self.reply(pcm), 3, "pcm")["data"]), 8)

    def test_led_replies(self):
        for lit in ([], [0, 51], list(range(p.MODEL_LED_COUNT))):
            self.assertEqual(p.check_reply(self.reply({"lit": lit}), 3, "leds"), {"lit": lit})
        for lit in (None, True, [True], [-1], [56], [1, 1], [1, 0], [1.0], [[1]], {}):
            with self.subTest(lit=lit), self.assertRaises(p.Violation):
                p.check_reply(self.reply({"lit": lit}), 3, "leds")
        with self.assertRaises(p.Violation):
            p.check_reply(self.reply({"lit": [], "text": "x"}), 3, "leds")

    def test_untrusted_replies_rejected(self):
        lcd = {"sequence": 4, "emulated_ms": 1.5, "data": base64.b64encode(bytes(1023)).decode()}
        pcm = {"start_frame": 0, "dropped": 0, "data": base64.b64encode(bytes(6)).decode()}
        boot = {"mounted": False, "card": "ok", "emulated_ms": 1.0, "frames": 1}
        cases = [
            (self.reply(lcd), "lcd"),
            (self.reply(pcm), "pcm"),
            (self.reply(boot), "boot"),
            (self.reply({"stopped": True, "path": "/tmp/x"}), "stop"),
            (self.reply({"stopped": True}, ident=4), "stop"),
            (self.reply({"stopped": True}, ident=0), "stop"),
            ({"v": 1, "id": 3, "ok": False, "error": {"code": "oops"}}, "stop"),
            ({"v": 1, "id": 3, "ok": False, "error": {"code": "internal", "log": "x"}}, "stop"),
            ({"v": 1, "id": 3, "ok": False, "error": {"code": "internal", "step": "card"}}, "boot"),
            ({"v": 1, "id": 3, "ok": True, "result": {}, "debug": 1}, "stop"),
        ]
        for message, op in cases:
            with self.subTest(message=message), self.assertRaises(p.Violation):
                p.check_reply(message, 3, op)

    def test_worker_refusal_carries_only_code_and_step(self):
        message = {"v": 1, "id": 3, "ok": False, "error": {"code": "boot_failed", "step": "card"}}
        with self.assertRaises(p.Refusal) as caught:
            p.check_reply(message, 3, "boot")
        self.assertEqual((caught.exception.code, caught.exception.step), ("boot_failed", "card"))

    def test_events(self):
        self.assertEqual(
            p.check_event({"v": 1, "event": "progress", "step": "ladder", "overall": 0.5}),
            ("progress", {"step": "ladder", "overall": 0.5}),
        )
        for message in (
            {"v": 1, "event": "progress", "step": "ladder", "overall": 1.5},
            {"v": 1, "event": "progress", "step": "/tmp", "overall": 0.5},
            {"v": 1, "event": "log", "text": "raw"},
            {"v": 1, "event": "hello", "protocol": 2, "mode": "stock", "landlock_abi": 8},
        ):
            with self.subTest(message=message), self.assertRaises(p.Violation):
                p.check_event(message)


HOSTILE = (
    None,
    True,
    False,
    0,
    -1,
    2**53 + 1,
    10**400,
    -(10**400),
    0.5,
    -0.0,
    1e308,
    float("inf"),
    float("nan"),
    "",
    "x",
    "ok",
    "ladder",
    [],
    ["progress"],
    [[1]],
    {},
    {"code": "internal"},
)


class DebugProtocolTests(unittest.TestCase):
    """The debugger's two read-only requests, on the parent's side."""

    REGISTERS = dict.fromkeys(p.DEBUG_REGISTERS, 0)

    def refused(self, op, args, code):
        with self.subTest(op=op, args=args), self.assertRaises(p.Violation) as caught:
            p.check_request(p.request(1, op, args))
        self.assertEqual(caught.exception.code, code)

    def reply(self, op, result, request):
        return p.check_reply({"v": 1, "id": 3, "ok": True, "result": result}, 3, op, request)

    def test_request_limits(self):
        first, end = p.DEBUG_DDR_START, p.DEBUG_DDR_END
        p.check_request(p.request(1, "debug_registers", {}))
        for address, size in ((first, 1), (first, 256), (end - 256, 256), (end - 1, 1)):
            p.check_request(p.request(1, "debug_memory", {"address": address, "size": size}))
        for address in (first - 1, end, 0, -1, 2**32, first + 0.0, True, "40000000", None, [first]):
            self.refused("debug_memory", {"address": address, "size": 1}, "invalid_argument")
        for size in (0, -1, 257, 2**31):
            self.refused("debug_memory", {"address": first, "size": size}, "limit_exceeded")
        for size in (1.0, True, "16", None):
            self.refused("debug_memory", {"address": first, "size": size}, "invalid_argument")
        self.refused("debug_memory", {"address": end - 255, "size": 256}, "invalid_argument")
        self.refused("debug_memory", {"address": first}, "invalid_argument")
        self.refused(
            "debug_memory", {"address": first, "size": 1, "data": "AA=="}, "invalid_argument"
        )
        self.refused("debug_registers", {"d0": 1}, "invalid_argument")

    def test_only_two_reads_exist(self):
        debug = {op for op in p.OPS if "debug" in op}
        self.assertEqual(debug, {"debug_registers", "debug_memory"})
        self.assertEqual(debug, p.DEBUG_OPS)
        self.refused("debug", {}, "unsupported")
        for op in ("debug_write", "debug_step", "debug_break", "debug_dump"):
            self.refused(op, {}, "invalid_command")

    def test_register_replies(self):
        full = dict(self.REGISTERS, d0=0xFFFF_FFFF, sr=0xFFFF)
        self.assertEqual(self.reply("debug_registers", full, {}), full)
        missing = dict(self.REGISTERS)
        del missing["a7"]
        for result in (
            missing,
            dict(self.REGISTERS, vbr=0),
            dict(self.REGISTERS, d0=2**32),
            dict(self.REGISTERS, d0=-1),
            dict(self.REGISTERS, sr=0x10000),
            dict(self.REGISTERS, pc="0"),
            dict(self.REGISTERS, pc=True),
        ):
            with self.subTest(result=result), self.assertRaises(p.Violation):
                self.reply("debug_registers", result, {})

    def test_memory_reply_has_the_requested_length(self):
        request = {"address": p.DEBUG_DDR_START, "size": 16}
        text = base64.b64encode(bytes(range(16))).decode()
        self.assertEqual(
            self.reply("debug_memory", {"data": text}, request)["data"], bytes(range(16))
        )
        for size in (0, 15, 17, 257):
            data = base64.b64encode(bytes(size)).decode()
            with self.subTest(size=size), self.assertRaises(p.Violation):
                self.reply("debug_memory", {"data": data}, request)
        for data in (text + "\n", "!" * 24, None, 5, [text]):
            with self.subTest(data=data), self.assertRaises(p.Violation):
                self.reply("debug_memory", {"data": data}, request)

    def test_opt_in_and_session_kind(self):
        for options in (
            {"execution": "bounded-idle", "debug": True},
            {"mode": "probe", "debug": True},
            {"debug": 1},
            {"debug": None},
        ):
            with self.subTest(options=options), self.assertRaises(errors.InvalidArgument):
                adapter.EmulatorSession("x.zip", **options)
        with adapter.EmulatorSession("x.zip") as session:
            session._state = adapter.State.READY
            self.assertRaises(errors.Unsupported, session.debug_registers)
            self.assertRaises(errors.Unsupported, session.debug_memory, p.DEBUG_DDR_START, 1)
            session._state = adapter.State.IDLE
        session = adapter.EmulatorSession("x.zip", debug=True)
        self.assertRaises(errors.InvalidState, session.debug_registers)
        with self.assertRaises(errors.InvalidArgument):
            session.start(storage=object())  # refused before the source is even read
        self.assertIs(session.state, adapter.State.FAILED)
        self.assertIsNone(session._workspace)


class HostileReplyTests(unittest.TestCase):
    """Malformed worker messages raise only Violation or Refusal."""

    def closed(self, check, *args):
        try:
            check(*args)
        except (p.Violation, p.Refusal):
            pass

    def test_review_reproductions(self):
        for message in (
            {"v": 1, "event": ["progress"]},
            {"v": 1, "event": {"progress": 1}, "step": "copy", "overall": 0.5},
            {"v": 1, "event": "progress", "step": "copy", "overall": 10**400},
            {"v": 1, "event": "progress", "step": ["copy"], "overall": 0.5},
        ):
            with self.subTest(message=message), self.assertRaises(p.Violation) as caught:
                p.check_event(message)
            self.assertEqual(caught.exception.code, "internal")
        # Both survive the real framing: they fit in a small JSON frame.
        for message in (
            {"v": 1, "event": ["x"]},
            {"v": 1, "event": "progress", "overall": 10**400, "step": "copy"},
        ):
            frame = p.encode(message, 512)
            decoded = p.check_version(p.decode(frame[p.HEADER.size :]))
            with self.assertRaises(p.Violation):
                p.check_event(decoded)

    def test_every_event_field_fails_closed(self):
        valid = {
            "hello": {"protocol": 1, "mode": "probe", "landlock_abi": 8},
            "progress": {"step": "copy", "overall": 0.5},
        }
        for name, fields in valid.items():
            self.assertEqual(p.check_event(dict(fields, v=1, event=name)), (name, fields))
            for key in fields:
                for value in HOSTILE:
                    with self.subTest(event=name, key=key, value=value):
                        self.closed(p.check_event, dict(fields, v=1, event=name, **{key: value}))
        for value in HOSTILE:
            with self.subTest(event=value):
                self.closed(p.check_event, {"v": 1, "event": value})
                self.closed(p.check_event, value)
        self.closed(
            p.check_event, {"v": 1, "event": "progress", "overall": 10**400, "step": "copy"}
        )

    def test_every_reply_field_fails_closed(self):
        lcd = base64.b64encode(bytes(p.LCD_BYTES)).decode()
        valid = {
            "leds": {"lit": [0, 51]},
            "boot": {"mounted": True, "card": "ok", "emulated_ms": 1.0, "frames": 1},
            "status": {
                "booted": True,
                "emulated_ms": 1,
                "halted": False,
                "frames": 0,
                "pcm_buffered": 0,
                "pcm_dropped": 0,
                "pending_inputs": p.MAX_QUEUED_INPUTS,
            },
            "diagnostics": {
                "mode": "stock",
                "landlock_abi": 8,
                "runtime_verified": True,
                "device": "Model:Cycles",
                "audio_rate": p.PCM_RATE,
                "booted": True,
            },
            "press": {"pending_inputs": 0},
            "advance": {"emulated_ms": 2.5, "frames": 3, "pcm_frames": 4, "halted": False},
            "lcd": {"sequence": 1, "emulated_ms": 0.0, "data": lcd},
            "pcm": {"start_frame": 0, "dropped": 0, "data": ""},
            "stop": {"stopped": True},
        }
        for op, result in valid.items():
            p.check_reply({"v": 1, "id": 3, "ok": True, "result": dict(result)}, 3, op)
            for key in result:
                for value in HOSTILE:
                    with self.subTest(op=op, key=key, value=value):
                        message = {
                            "v": 1,
                            "id": 3,
                            "ok": True,
                            "result": dict(result, **{key: value}),
                        }
                        self.closed(p.check_reply, message, 3, op)
            for value in HOSTILE:
                with self.subTest(op=op, result=value):
                    self.closed(
                        p.check_reply, {"v": 1, "id": 3, "ok": True, "result": value}, 3, op
                    )
        for field in ("id", "ok", "error"):
            for value in HOSTILE:
                with self.subTest(field=field, value=value):
                    error = {"v": 1, "id": 3, "ok": False, "error": {"code": "internal"}}
                    self.closed(p.check_reply, dict(error, **{field: value}), 3, "status")
        for code in HOSTILE:
            for step in HOSTILE:
                error = {"code": code, "step": step}
                with self.subTest(code=code, step=step):
                    self.closed(
                        p.check_reply, {"v": 1, "id": 3, "ok": False, "error": error}, 3, "boot"
                    )
        for value in HOSTILE:
            self.closed(p.check_reply, value, 3, "status")

    def test_numbers_are_exact(self):
        self.assertFalse(p._number(10**400))
        self.assertFalse(p._number(float("nan")))
        self.assertFalse(p._number(True))
        self.assertTrue(p._number(10**12))
        self.assertFalse(p._number(10**12 + 1))
        status = p.RESULTS["diagnostics"]["audio_rate"]
        self.assertFalse(status(48000.0))
        self.assertTrue(status(p.PCM_RATE) and status(None))

    def test_adapter_raises_protocol_error(self):
        """The adapter's reader path turns each case into ProtocolError."""
        session = adapter.EmulatorSession.probe()
        r, w = pipe(self)
        session._reader = p.Reader(r, p.MAX_REPLY)
        cases = [
            (adapter.State.STARTING, None, None, {"v": 1, "event": ["hello"]}),
            (
                adapter.State.BOOTING,
                1,
                "boot",
                {"v": 1, "event": "progress", "step": "copy", "overall": 10**400},
            ),
            (
                adapter.State.READY,
                2,
                "status",
                {"v": 1, "id": 2, "ok": True, "result": {"booted": [1]}},
            ),
            (
                adapter.State.READY,
                3,
                "advance",
                {
                    "v": 1,
                    "id": 3,
                    "ok": True,
                    "result": {
                        "emulated_ms": 10**400,
                        "frames": 1,
                        "pcm_frames": 0,
                        "halted": False,
                    },
                },
            ),
            (
                adapter.State.READY,
                4,
                "status",
                {"v": 1, "id": 4, "ok": False, "error": {"code": ["internal"]}},
            ),
        ]
        for state, ident, op, message in cases:
            with self.subTest(message=message):
                session._state = state
                p.write_frame(w, message, p.MAX_REPLY)
                with self.assertRaises(errors.ProtocolError):
                    session._wait(ident, op, 5, None, None)


class DescriptorTests(unittest.TestCase):
    """One owner closes each parent pipe end once. No worker is started."""

    def setUp(self):
        self.workspaces = OwnWorkspaces(self)
        self.fds = descriptors()

    def assertRestored(self, session):
        self.assertEqual(descriptors(), self.fds)
        self.assertEqual(self.workspaces.left(), [])
        self.assertIs(session.state, adapter.State.FAILED)
        report = session.stop()
        self.assertFalse(report.started)
        self.assertTrue(report.workspace_removed)
        self.assertEqual(descriptors(), self.fds)

    def test_release_never_closes_a_reused_number(self):
        res = adapter._Resources(None)
        numbers = res.pipe("r", "w")
        res.close("r")
        res.close_all()
        self.assertEqual(res.fds, {})
        opened = reuse(numbers, self)
        res.close_all()
        res.reap()
        for fd in opened:
            os.fstat(fd)  # still open

    def test_second_pipe_failure(self):
        real = os.pipe
        calls = []

        def failing():
            calls.append(1)
            if len(calls) == 2:
                raise OSError(24, "Too many open files")
            return real()

        session = adapter.EmulatorSession.probe()
        with (
            mock.patch.object(adapter.EmulatorSession, "_require_runtime"),
            mock.patch.object(adapter.os, "pipe", side_effect=failing),
        ):
            with self.assertRaises(OSError):
                session.start()
        self.assertEqual(len(calls), 2)
        self.assertRestored(session)

    def test_spawn_failure(self):
        session = adapter.EmulatorSession.probe()
        with (
            mock.patch.object(adapter.EmulatorSession, "_require_runtime"),
            mock.patch.object(adapter.subprocess, "Popen", side_effect=OSError(2, "absent")),
        ):
            with self.assertRaises(OSError):
                session.start()
        self.assertRestored(session)


class AdapterTests(unittest.TestCase):
    def setUp(self):
        parent = tempfile.TemporaryDirectory()
        self.addCleanup(parent.cleanup)
        self.root = Path(parent.name)
        self.workspaces = OwnWorkspaces(self)

    def assertNothingStarted(self, session):
        self.assertIs(session.state, adapter.State.FAILED)
        self.assertIsNone(session._proc)
        self.assertEqual(self.workspaces.created, [])
        report = session.stop()
        self.assertFalse(report.started)
        self.assertIs(session.stop(), report)

    def test_missing_firmware_rejected_before_boot(self):
        session = adapter.EmulatorSession(self.root / NAME)
        with self.assertRaises(errors.FirmwareRejected):
            session.start()
        self.assertNothingStarted(session)

    def test_wrong_firmware_rejected_before_boot(self):
        for name in (NAME, "other.zip", "notes.txt"):
            with self.subTest(name=name):
                source = self.root / name
                source.write_bytes(bytes(SIZE))
                session = adapter.EmulatorSession(source)
                with self.assertRaises(errors.FirmwareRejected):
                    session.start()
                self.assertNothingStarted(session)
                self.assertEqual(source.read_bytes(), bytes(SIZE))

    def test_missing_runtime_blocks_probe(self):
        session = adapter.EmulatorSession.probe()
        with mock.patch.object(adapter, "PYTHON", self.root / "absent"):
            with self.assertRaises(errors.RuntimeUnavailable):
                session.start()
        self.assertNothingStarted(session)

    def test_requests_before_start(self):
        session = adapter.EmulatorSession(self.root / NAME)
        with self.assertRaises(errors.InvalidState):
            session.advance(10)
        with self.assertRaises(errors.InvalidState):
            session.status()
        with self.assertRaises(errors.LimitExceeded):
            session.advance(p.MAX_ADVANCE_MS + 1)
        with self.assertRaises(errors.Unsupported):
            session.invoke("snapshot")
        with self.assertRaises(errors.InvalidCommand):
            session.invoke("format_card")
        with self.assertRaises(errors.InvalidArgument):
            session.press("")
        with self.assertRaises(errors.InvalidCommand):
            session.invoke("boot")
        first = session.stop()
        self.assertIs(session.state, adapter.State.STOPPED)
        self.assertIs(session.stop(), first)
        with self.assertRaises(errors.InvalidState):
            session.start()

    def test_constructor_contract(self):
        with self.assertRaises(errors.InvalidArgument):
            adapter.EmulatorSession()
        with self.assertRaises(errors.InvalidArgument):
            adapter.EmulatorSession(self.root / NAME, mode="probe")
        with self.assertRaises(errors.InvalidArgument):
            adapter.EmulatorSession(self.root / NAME, mode="custom")
        with self.assertRaises(errors.InvalidArgument):
            adapter.EmulatorSession(self.root / NAME, execution="unknown")
        with self.assertRaises(errors.InvalidArgument):
            adapter.EmulatorSession(mode="probe", execution="bounded-idle")
        self.assertEqual(adapter.EmulatorSession(self.root / NAME).execution, "baseline")

    def test_lcd_and_pcm_views(self):
        data = bytearray(p.LCD_BYTES)
        data[0] = 0x80
        data[-1] = 0x01
        frame = adapter.LcdFrame(1, 0.0, bytes(data))
        self.assertTrue(frame.pixel(0, 0) and frame.pixel(127, 63))
        self.assertFalse(frame.pixel(1, 0))
        self.assertEqual(frame.lit(), 2)
        block = adapter.PcmBlock(0, 0, (-32768).to_bytes(2, "little", signed=True) + bytes(2))
        self.assertEqual((block.frames, block.peaks()), (1, [32768, 0]))
        self.assertEqual(adapter.PcmBlock(0, 0, b"").peaks(), [0, 0])

    def test_every_worker_code_is_typed(self):
        self.assertEqual(set(errors.BY_CODE), set(p.ERRORS))
        for code, (cls, _text) in errors.BY_CODE.items():
            self.assertTrue(issubclass(cls, errors.StudioError), code)


if __name__ == "__main__":
    unittest.main()
