"""Versioned, bounded pipe protocol between Studio and one emulator worker.

Shared by the parent and the confined worker, so it imports only the
standard library and never the rest of the package. A frame is a four-byte
big-endian length and one UTF-8 JSON object. Every message carries ``v``.
Worker errors carry a code from ``ERRORS`` and, for boot failures, a step
name from ``STEPS``. They never carry free text, paths or log lines.
"""

import base64
import binascii
import json
import math
import os
import select
import struct
import time

VERSION = 1
HEADER = struct.Struct(">I")
MAX_REQUEST = 4096
MAX_REPLY = 512 * 1024

# Work limits for one request, or for input still queued in the panel.
MAX_ADVANCE_MS = 1000
MAX_DETENTS = 16
MAX_PCM_FRAMES = 48_000
MAX_DEBUG_BYTES = 256
# Model:Cycles canonical 128 MiB DDR range. The worker checks the pinned
# machine's geometry and its actual page mappings again before reading.
DEBUG_DDR_START = 0x4000_0000
DEBUG_DDR_END = 0x4800_0000
DEBUG_REGISTERS = tuple(f"{bank}{i}" for bank in ("d", "a") for i in range(8)) + ("pc", "sr")
# Input changes the emulated panel may hold across any number of advances:
# key and pad state changes plus outstanding encoder detents.
MAX_PENDING_INPUTS = 32
# A release of a held control is accepted above that limit, at most once per
# control: 32 scanned keys and 6 pads on the Model:Cycles panel.
MAX_PANEL_CONTROLS = 38
MAX_QUEUED_INPUTS = MAX_PENDING_INPUTS + MAX_PANEL_CONTROLS
MAX_NAME = 16
PCM_BUFFER_FRAMES = 96_000  # two seconds at 48 kHz, oldest frames dropped first
READY_LCD_MS = 3000
MAX_ID = 2**31 - 1

LCD_WIDTH = 128
LCD_HEIGHT = 64
LCD_BYTES = LCD_WIDTH * LCD_HEIGHT // 8
PCM_RATE = 48_000
MODEL_LED_COUNT = 56

# bootstrap.STEPS of the pinned digiemu, in order.
STEPS = ("copy", "extract", "card", "ladder", "intro", "settle")
MODES = ("probe", "stock")
EXECUTION_MODES = ("baseline", "bounded-idle")
OPS = {
    "boot": {},
    "status": {},
    "diagnostics": {},
    "lcd": {},
    "leds": {},
    "stop": {},
    "press": {"control": "name"},
    "release": {"control": "name"},
    "turn": {"encoder": "encoder", "detents": "detents"},
    "advance": {"ms": "ms"},
    "pcm": {"max_frames": "frames"},
    "debug_registers": {},
    "debug_memory": {"address": "debug_address", "size": "debug_size"},
}
DEBUG_OPS = frozenset(("debug_registers", "debug_memory"))
# Operations that later milestones may add. Named so a request for one gets
# a clear refusal instead of looking like a typing mistake.
UNSUPPORTED = (
    "load",
    "snapshot",
    "restore",
    "reset",
    "storage",
    "audio_output",
    "export",
    "midi",
    "usb",
    "debug",
    "custom_firmware",
)
ERRORS = (
    "protocol_version",
    "invalid_command",
    "invalid_argument",
    "limit_exceeded",
    "unsupported",
    "invalid_state",
    "guest_halted",
    "boot_failed",
    "cancelled",
    "internal",
)


class Violation(Exception):
    """A message broke the protocol. ``code`` is one of ERRORS."""

    def __init__(self, code, detail=""):
        super().__init__(f"{code}: {detail}" if detail else code)
        self.code = code
        self.detail = detail


class Refusal(Exception):
    """A well-formed worker error reply. ``code`` is one of ERRORS."""

    def __init__(self, code, step=None):
        super().__init__(code)
        self.code = code
        self.step = step


class Closed(Exception):
    """The peer closed its end of the pipe."""


class Expired(Exception):
    """The deadline passed before a complete frame arrived."""


# -- framing ------------------------------------------------------------------


def _reject_constant(name):
    raise ValueError(f"non-finite number {name}")


def _unique(pairs):
    out = {}
    for key, value in pairs:
        if key in out:
            raise ValueError("duplicate key")
        out[key] = value
    return out


def encode(message, limit):
    body = json.dumps(message, separators=(",", ":"), allow_nan=False, sort_keys=True).encode()
    if not body or len(body) > limit:
        raise Violation("limit_exceeded", "message too large")
    return HEADER.pack(len(body)) + body


def decode(body):
    try:
        message = json.loads(
            body.decode("utf-8"), object_pairs_hook=_unique, parse_constant=_reject_constant
        )
    except (UnicodeDecodeError, ValueError, RecursionError) as exc:
        raise Violation("invalid_command", "malformed JSON") from exc
    if not isinstance(message, dict):
        raise Violation("invalid_command", "frame is not an object")
    return message


def check_version(message):
    version = message.get("v")
    if type(version) is not int or version != VERSION:
        raise Violation("protocol_version", "unsupported protocol version")
    return message


def write_frame(fd, message, limit):
    data = memoryview(encode(message, limit))
    while data:
        written = os.write(fd, data)
        data = data[written:]


def read_exact(fd, size):
    """Blocking read of exactly ``size`` bytes, for the worker side."""
    chunks = bytearray()
    while len(chunks) < size:
        part = os.read(fd, size - len(chunks))
        if not part:
            raise Closed()
        chunks += part
    return bytes(chunks)


def read_frame(fd, limit):
    """Blocking read of one frame. Enforces ``limit`` before reading the body."""
    (size,) = HEADER.unpack(read_exact(fd, HEADER.size))
    if not 0 < size <= limit:
        raise Violation("limit_exceeded", "frame too large")
    return decode(read_exact(fd, size))


class Reader:
    """Deadline-aware frame reader for the parent side of the pipe."""

    def __init__(self, fd, limit):
        self.fd = fd
        self.limit = limit
        self.buffer = bytearray()
        self.poll = select.poll()
        self.poll.register(fd, select.POLLIN | select.POLLHUP | select.POLLERR)

    def _frame(self):
        if len(self.buffer) < HEADER.size:
            return None
        (size,) = HEADER.unpack_from(self.buffer)
        if not 0 < size <= self.limit:
            raise Violation("limit_exceeded", "frame too large")
        end = HEADER.size + size
        if len(self.buffer) < end:
            return None
        body = bytes(self.buffer[HEADER.size : end])
        del self.buffer[:end]
        return check_version(decode(body))

    def read(self, until, slice_s=0.2):
        """-> one frame, or None when ``slice_s`` passed without one.

        Raises Expired once the monotonic ``until`` has passed and Closed on
        end of file.
        """
        while True:
            frame = self._frame()
            if frame is not None:
                return frame
            remaining = until - time.monotonic()
            if remaining <= 0:
                raise Expired()
            wait = min(remaining, slice_s)
            if not self.poll.poll(max(1, math.ceil(wait * 1000))):
                return None
            part = os.read(self.fd, 65536)
            if not part:
                raise Closed()
            self.buffer += part
            if len(self.buffer) > HEADER.size + self.limit:
                raise Violation("limit_exceeded", "frame too large")


# -- validation ---------------------------------------------------------------


def _int(value, low, high):
    return type(value) is int and low <= value <= high


def _name(value):
    return (
        isinstance(value, str)
        and 0 < len(value) <= MAX_NAME
        and value.isascii()
        and value.isprintable()
        and value == value.strip()
    )


def check_argument(kind, value):
    """Raise Violation unless ``value`` is a valid argument of ``kind``."""
    if kind == "name":
        ok = _name(value)
    elif kind == "velocity":
        ok = _int(value, 1, 127)
    elif kind == "encoder":
        ok = _int(value, 1, 16) or _name(value)
    elif kind == "detents":
        ok = type(value) is int
        if ok and not (value and abs(value) <= MAX_DETENTS):
            raise Violation("limit_exceeded", f"detents must be 1..{MAX_DETENTS} either way")
    elif kind == "ms":
        ok = type(value) is int
        if ok and not 1 <= value <= MAX_ADVANCE_MS:
            raise Violation("limit_exceeded", f"advance must be 1..{MAX_ADVANCE_MS} ms")
    elif kind == "frames":
        ok = type(value) is int
        if ok and not 1 <= value <= MAX_PCM_FRAMES:
            raise Violation("limit_exceeded", f"max_frames must be 1..{MAX_PCM_FRAMES}")
    elif kind == "debug_address":
        ok = _int(value, DEBUG_DDR_START, DEBUG_DDR_END - 1)
    elif kind == "debug_size":
        ok = type(value) is int
        if ok and not 1 <= value <= MAX_DEBUG_BYTES:
            raise Violation("limit_exceeded", f"size must be 1..{MAX_DEBUG_BYTES} bytes")
    else:
        ok = False
    if not ok:
        raise Violation("invalid_argument", f"bad {kind}")


def check_operation(op, args):
    """Validate an operation name and arguments. -> (op, args)."""
    if not isinstance(op, str) or not op.isascii() or len(op) > 32:
        raise Violation("invalid_command", "operation must be a short name")
    if op in UNSUPPORTED:
        raise Violation("unsupported", op)
    if op not in OPS:
        raise Violation("invalid_command", "unknown operation")
    if not isinstance(args, dict):
        raise Violation("invalid_argument", "args must be an object")
    schema = OPS[op]
    if op == "press" and "velocity" in args:
        schema = dict(schema, velocity="velocity")
    if set(args) != set(schema):
        raise Violation("invalid_argument", "unexpected or missing arguments")
    for key, kind in schema.items():
        check_argument(kind, args[key])
    if op == "debug_memory" and args["address"] + args["size"] > DEBUG_DDR_END:
        raise Violation("invalid_argument", "range crosses the end of canonical DDR")
    return op, args


def request(ident, op, args):
    check_operation(op, args)
    if not _int(ident, 1, MAX_ID):
        raise Violation("invalid_argument", "bad request id")
    return {"v": VERSION, "id": ident, "op": op, "args": args}


def check_request(message):
    """Worker side. -> (id, op, args). Check the id before the version."""
    ident = message.get("id")
    if not _int(ident, 1, MAX_ID):
        raise Violation("invalid_command", "bad request id")
    check_version(message)
    if set(message) != {"v", "id", "op", "args"}:
        raise Violation("invalid_command", "unexpected fields")
    op, args = check_operation(message["op"], message["args"])
    return ident, op, args


# -- replies (untrusted on the parent side) -----------------------------------


def _number(value, low=0.0, high=1e12):
    # Compare an int exactly: math.isfinite overflows on a huge integer.
    if type(value) is int:
        return low <= value <= high
    return type(value) is float and math.isfinite(value) and low <= value <= high


def _count(value):
    return _int(value, 0, 2**53)


def _base64(value, maximum):
    if not isinstance(value, str) or len(value) > (maximum + 2) // 3 * 4:
        return None
    try:
        return base64.b64decode(value.encode("ascii"), validate=True)
    except (binascii.Error, UnicodeEncodeError, ValueError):
        return None


def _model_leds(value):
    return (
        type(value) is list
        and len(value) <= MODEL_LED_COUNT
        and all(_int(led, 0, MODEL_LED_COUNT - 1) for led in value)
        and all(left < right for left, right in zip(value, value[1:], strict=False))
    )


EVENTS = {
    "hello": {
        "protocol": lambda v: v == VERSION and type(v) is int,
        "mode": lambda v: type(v) is str and v in MODES,
        "landlock_abi": lambda v: _int(v, 5, 1000),
    },
    "progress": {
        "step": lambda v: type(v) is str and v in STEPS,
        "overall": lambda v: _number(v, 0.0, 1.0),
    },
}

RESULTS = {
    "boot": {
        "mounted": lambda v: v is True,
        "card": lambda v: v == "ok",
        "emulated_ms": _number,
        "frames": _count,
    },
    "status": {
        "booted": lambda v: type(v) is bool,
        "emulated_ms": _number,
        "halted": lambda v: type(v) is bool,
        "frames": _count,
        "pcm_buffered": lambda v: _int(v, 0, PCM_BUFFER_FRAMES),
        "pcm_dropped": _count,
        "pending_inputs": lambda v: _int(v, 0, MAX_QUEUED_INPUTS),
    },
    "diagnostics": {
        "mode": lambda v: type(v) is str and v in MODES,
        "landlock_abi": lambda v: _int(v, 5, 1000),
        "runtime_verified": lambda v: v is True,
        "device": lambda v: v is None or v == "Model:Cycles",
        "audio_rate": lambda v: v is None or _int(v, PCM_RATE, PCM_RATE),
        "booted": lambda v: type(v) is bool,
    },
    "press": {"pending_inputs": lambda v: _int(v, 0, MAX_QUEUED_INPUTS)},
    "release": {"pending_inputs": lambda v: _int(v, 0, MAX_QUEUED_INPUTS)},
    "turn": {"pending_inputs": lambda v: _int(v, 0, MAX_QUEUED_INPUTS)},
    "advance": {
        "emulated_ms": _number,
        "frames": _count,
        "pcm_frames": _count,
        "halted": lambda v: type(v) is bool,
    },
    "lcd": {
        "sequence": _count,
        "emulated_ms": _number,
        "data": lambda v: (d := _base64(v, LCD_BYTES)) is not None and len(d) == LCD_BYTES,
    },
    "leds": {"lit": _model_leds},
    "pcm": {
        "start_frame": _count,
        "dropped": _count,
        "data": lambda v: (d := _base64(v, MAX_PCM_FRAMES * 4)) is not None and len(d) % 4 == 0,
    },
    "debug_registers": {
        **dict.fromkeys(DEBUG_REGISTERS, lambda v: _int(v, 0, 0xFFFF_FFFF)),
        "sr": lambda v: _int(v, 0, 0xFFFF),
    },
    "debug_memory": {"data": lambda v: isinstance(v, str)},
    "stop": {"stopped": lambda v: v is True},
}


def _fields(body, schema, what):
    if not isinstance(body, dict) or set(body) != set(schema):
        raise Violation("internal", f"unexpected {what} fields")
    for key, valid in schema.items():
        if not valid(body[key]):
            raise Violation("internal", f"invalid {what} field {key}")
    return body


def _fail_closed(check):
    """Turn any unexpected exception while checking an untrusted worker
    message into a Violation, so a malformed reply never escapes the typed
    failure path. Each check also tests types first; this is the backstop."""

    def wrapper(message, *args):
        try:
            if not isinstance(message, dict):
                raise Violation("internal", "message is not an object")
            return check(message, *args)
        except (Violation, Refusal):
            raise
        except Exception as exc:
            raise Violation("internal", "malformed worker message") from exc

    wrapper.__name__ = check.__name__
    wrapper.__doc__ = check.__doc__
    return wrapper


@_fail_closed
def check_event(message):
    """Parent side. -> (name, fields) of a validated worker event."""
    name = message.get("event")
    if type(name) is not str or name not in EVENTS:
        raise Violation("internal", "unexpected event")
    if set(message) - {"v", "event"} != set(EVENTS[name]):
        raise Violation("internal", "unexpected event fields")
    fields = {k: v for k, v in message.items() if k not in ("v", "event")}
    return name, _fields(fields, EVENTS[name], "event")


@_fail_closed
def check_reply(message, ident, op, args=None):
    """Parent side. -> validated result. Raises Refusal for a worker error
    reply and Violation when the reply itself breaks the protocol."""
    if set(message) not in ({"v", "id", "ok", "result"}, {"v", "id", "ok", "error"}):
        raise Violation("internal", "unexpected reply fields")
    # Id 0 answers a frame the worker could not attribute to a request.
    if type(message["id"]) is not int or message["id"] not in (ident, 0):
        raise Violation("internal", "reply for another request")
    if message["id"] == 0 and message["ok"] is not False:
        raise Violation("internal", "unattributed result")
    if message["ok"] is True and "result" in message:
        result = _fields(message["result"], RESULTS[op], "result")
        if op == "pcm":
            result["data"] = base64.b64decode(result["data"])
            if len(result["data"]) // 4 > MAX_PCM_FRAMES:
                raise Violation("internal", "too many PCM frames")
        elif op == "lcd":
            result["data"] = base64.b64decode(result["data"])
        elif op == "debug_memory":
            data = _base64(result["data"], MAX_DEBUG_BYTES)
            if args is None or data is None or len(data) != args["size"]:
                raise Violation("internal", "wrong length or encoding for debug memory")
            if base64.b64encode(data).decode("ascii") != result["data"]:
                raise Violation("internal", "invalid debug memory encoding")
            result = {"data": data}
        return result
    error = message.get("error")
    if message["ok"] is not False or not isinstance(error, dict):
        raise Violation("internal", "malformed error reply")
    code = error.get("code")
    if type(code) is not str or code not in ERRORS or set(error) - {"code", "step"}:
        raise Violation("internal", "unknown error code")
    step = error.get("step")
    if step is not None and (code != "boot_failed" or type(step) is not str or step not in STEPS):
        raise Violation("internal", "unknown boot step")
    raise Refusal(code, step)
