"""Confined emulator worker for one Studio session. Started only by adapter.py.

Runs under the P01 interpreter with ``-IBu``. Applies the P02 confinement and
runtime checks before importing digiemu. Protocol frames use two inherited
pipes. The console (fd 1 and 2) goes to a private log that the parent never
reads or forwards. Error replies carry protocol codes only.
"""

import base64
import ctypes
import hashlib
import os
import resource
import signal
import stat
import sys
import traceback
from pathlib import Path

HERE = Path(__file__).resolve().parent
SCRIPTS = HERE.parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
sys.path.insert(0, str(HERE))

import protocol as p  # noqa: E402
from drive_image import CARD_NAME, stream_card  # noqa: E402
from stock import NAME, SHA  # noqa: E402
from stock_worker import confine, patch_card_timestamps, read_rules, verify_runtime  # noqa: E402

PREFIX = "cycles-p03-"
IDLE_YIELD = 20_000  # longrun.build's stock yield interval


class Interrupted(BaseException):
    """SIGTERM outside a boot. Ends the worker through its cleanup path."""


class Refused(Exception):
    def __init__(self, code, step=None):
        super().__init__(code)
        self.code = code
        self.step = step


def bound_idle_skip(session, longrun):
    """Credit only self-branches that cannot deliver an interrupt or yield."""
    from unicorn.m68k_const import UC_M68K_REG_PC

    if session.stepper is not True or session.strict is not None:
        raise RuntimeError("bounded idle requires the stock fast stepper")
    stepper = longrun._fast_stepper(session.m)
    spins = session.ev["idle_spins"]
    tx = session.ev["edma_tx"]
    if type(spins["n"]) is not int or type(tx.pending) is not int:
        raise RuntimeError("pinned idle bookkeeping is unavailable")
    sites = frozenset(longrun.db.find_idle_spins(session.main_img, longrun.db.MAIN_LOAD))
    uc = session.m.uc

    def skip(blocks):
        # The pinned idle hook already added this proposal to spins["n"].
        # Undo it first, leaving the current (real) branch in the count.
        if blocks != stepper.left or spins["n"] <= blocks:
            raise RuntimeError("pinned idle budget contract changed")
        current = spins["n"] - blocks
        spins["n"] = current
        before_yield = IDLE_YIELD - (current - 1) % IDLE_YIELD - 2
        if before_yield <= 0 or tx.pending:
            return
        pc = uc.reg_read(UC_M68K_REG_PC)
        if pc not in sites or uc.mem_read(pc, 2) != b"\x60\xfe":
            # A completion can have redirected the PC during this callback.
            return
        credit = min(blocks, before_yield)
        spins["n"] += credit
        stepper.blocks += credit
        stepper.left -= credit

    stepper.idle_skip = skip


def open_session(paths, dev, execution):
    from emu import longrun
    from emu.session import Session

    if execution == "baseline":
        return Session(paths.gui, paths.syx, ddr=dev.ddr_bytes)

    build = longrun.build

    def build_interactive(*args, **kwargs):
        # Session fixes this at False. The upstream GUI uses True.
        kwargs["fast_idle"] = True
        kwargs["idle_yield"] = IDLE_YIELD
        return build(*args, **kwargs)

    # One single-threaded worker. Limit the substitution to construction;
    # bootstrap and other workers retain their paths.
    longrun.build = build_interactive
    try:
        session = Session(paths.gui, paths.syx, ddr=dev.ddr_bytes)
    finally:
        longrun.build = build
    try:
        bound_idle_skip(session, longrun)
    except Exception:
        session.close()
        raise
    return session


class Worker:
    def __init__(
        self, mode, cmd, reply, abi, execution="baseline", *, persistent=False, debug=False
    ):
        self.mode = mode
        self.cmd = cmd
        self.reply = reply
        self.abi = abi
        self.execution = execution
        self.debug = debug and mode == "stock" and execution == "baseline" and not persistent
        self.persistent = persistent
        self.card_path = None
        self.booting = False
        self.cancel = False
        self.session = None
        self.device = None
        self.sequence = 0
        self.kept = 0
        self.pcm = bytearray()
        self.pcm_total = 0
        self.pcm_dropped = 0

    # -- plumbing -------------------------------------------------------------
    def send(self, message):
        p.write_frame(self.reply, dict(message, v=p.VERSION), p.MAX_REPLY)

    def on_term(self, signum, frame):
        if self.booting:
            self.cancel = True  # bootstrap.first_run checks between chunks
        else:
            raise Interrupted()

    def serve(self):
        self.send(
            {"event": "hello", "protocol": p.VERSION, "mode": self.mode, "landlock_abi": self.abi}
        )
        while True:
            try:
                message = p.read_frame(self.cmd, p.MAX_REQUEST)
            except p.Closed:
                return
            except p.Violation as exc:
                if exc.detail == "frame too large":
                    return  # the stream cannot be resynchronised
                self.send({"id": 0, "ok": False, "error": {"code": exc.code}})
                continue
            ident = message.get("id")
            if type(ident) is not int or not 1 <= ident <= p.MAX_ID:
                ident = 0
            op = None
            try:
                ident, op, args = p.check_request(message)
                result = getattr(self, "op_" + op)(**args)
            except p.Violation as exc:
                self.send({"id": ident, "ok": False, "error": {"code": exc.code}})
                continue
            except Refused as exc:
                error = {"code": exc.code}
                if exc.step in p.STEPS:
                    error["step"] = exc.step
                self.send({"id": ident, "ok": False, "error": error})
                if exc.code in ("boot_failed", "cancelled"):
                    return
                continue
            except Interrupted:
                raise
            except Exception:
                if op not in p.DEBUG_OPS:
                    traceback.print_exc()  # private log only
                self.send({"id": ident, "ok": False, "error": {"code": "internal"}})
                return
            self.send({"id": ident, "ok": True, "result": result})
            if op == "stop":
                return

    # -- guest helpers --------------------------------------------------------
    def live(self):
        if self.session is None:
            raise Refused("invalid_state")
        if self.session.halted:
            raise Refused("guest_halted")
        return self.session

    def collect(self):
        """Move new guest frames and PCM into bounded buffers."""
        s = self.session
        self.sequence += len(s.frames) - self.kept
        del s.frames[:-1]
        self.kept = len(s.frames)
        del s.inputs[:]
        if s.pcm:
            self.pcm += s.pcm
            self.pcm_total += len(s.pcm) // 4
            del s.pcm[:]
            extra = len(self.pcm) // 4 - p.PCM_BUFFER_FRAMES
            if extra > 0:
                del self.pcm[: extra * 4]
                self.pcm_dropped += extra

    def frame(self):
        return self.session.frames[-1] if self.session.frames else (None, None)

    @staticmethod
    def rows(buf):
        """digiemu page layout -> row-major 1 bit per pixel, MSB leftmost."""
        out = bytearray(p.LCD_BYTES)
        for y in range(p.LCD_HEIGHT):
            page, bit = 7 - y // 8, y % 8
            for x in range(p.LCD_WIDTH):
                if buf[page + 8 * x] >> bit & 1:
                    out[y * 16 + x // 8] |= 0x80 >> (x % 8)
        return bytes(out)

    # -- operations -----------------------------------------------------------
    def op_boot(self):
        if self.mode != "stock" or self.session is not None or self.device is not None:
            raise Refused("invalid_state")
        from emu import bootstrap as bs
        from emu import device, fwcheck, panel

        source = Path.cwd().parent / "input" / NAME
        if hashlib.sha256(source.read_bytes()).hexdigest() != SHA:
            raise Refused("boot_failed", "copy")
        patch_card_timestamps()
        paths, dev = fwcheck.prepare(str(source), str(Path.cwd()), role="session")
        self.device = dev
        _, fw = device.identify(paths.syx, fwcheck._devices_dir())
        first_boot = True
        staged = source.with_name(CARD_NAME)
        if self.persistent and staged.exists():
            try:
                with staged.open("rb") as previous, open(paths.card, "xb") as card:
                    stream_card(previous.fileno(), card.fileno())
                if bs.check_initialised_card(paths.card):
                    raise ValueError("persistent card is uninitialised")
                # The adapter only stages a previously accepted card. Record
                # that provenance in this new home so bootstrap cannot
                # mistake a deliberately emptied card for a half-install.
                bs.write_state(paths, {"first_boot": {"syx_sha256": SHA}})
            except (OSError, ValueError) as exc:
                raise Refused("boot_failed", "card") from exc
            first_boot = False
        shown = [None, -1.0]

        def progress(event):
            overall = event.data.get("overall")
            if event.step not in p.STEPS or not isinstance(overall, (int, float)):
                return
            overall = round(min(1.0, max(0.0, float(overall))), 2)
            if [event.step, overall] != shown:
                shown[:] = [event.step, overall]
                self.send({"event": "progress", "step": event.step, "overall": overall})

        self.booting = True
        try:
            bs.first_run(
                paths,
                progress=progress,
                cancel=lambda: self.cancel,
                options={"ddr": dev.ddr_bytes},
            )
        except bs.Cancelled as exc:
            raise Refused("cancelled") from exc
        except bs.StepFailed as exc:
            traceback.print_exc()
            raise Refused("boot_failed", exc.step) from exc
        finally:
            self.booting = False
        if self.cancel:
            raise Refused("cancelled")
        try:
            accepted = bs.accept_settled(paths, fw.acceptance, first_boot=first_boot)
        except bs.StepFailed as exc:
            raise Refused("boot_failed", "settle") from exc
        if (
            accepted["card"] != ("ok" if first_boot else "initialised")
            or (accepted["ram"] or {}).get("mounted_u32") != 1
        ):
            raise Refused("boot_failed", "settle")
        self.session = s = open_session(paths, dev, self.execution)
        queue = PanelQueue(s)  # fail closed if the pinned panel lacks its API
        if not callable(getattr(queue.panel, "lit", None)):
            raise RuntimeError("the pinned panel has no LED state")
        ready = self.await_ready(bs.SETTLE["min_lit"], panel.lit)
        self.card_path = paths.card
        return ready

    def await_ready(self, threshold, lit):
        """Ready needs a latched main-UI frame above the +Drive overlay limit
        from a guest that is still running after the chunk that drew it."""
        s = self.session
        waited = 0
        while waited < p.READY_LCD_MS and not s.halted:
            s.run_ms(100)
            waited += 100
            self.collect()
            if s.halted:  # the chunk that latched a frame may also have halted
                break
            _, buf = self.frame()
            if buf and threshold < len(lit(buf)) < p.LCD_WIDTH * p.LCD_HEIGHT:
                return {
                    "mounted": True,
                    "card": "ok",
                    "emulated_ms": round(s.ms, 3),
                    "frames": self.sequence,
                }
        raise Refused("boot_failed", "settle")

    def op_status(self):
        s = self.session
        return {
            "booted": s is not None,
            "emulated_ms": round(s.ms, 3) if s else 0.0,
            "halted": bool(s and s.halted),
            "frames": self.sequence,
            "pcm_buffered": len(self.pcm) // 4,
            "pcm_dropped": self.pcm_dropped,
            "pending_inputs": PanelQueue(s).pending() if s else 0,
        }

    def op_diagnostics(self):
        dev = self.device
        return {
            "mode": self.mode,
            "landlock_abi": self.abi,
            "runtime_verified": True,
            "device": dev.name if dev else None,
            "audio_rate": (dev.audio or {}).get("rate") if dev else None,
            "booted": self.session is not None,
        }

    def _input(self, cost, action, release=None):
        """Queue one input if the panel's outstanding work stays bounded.

        The count is read from the panel itself, so it follows work across
        advances. A release of a control whose last wanted state is down may
        use the reserve, so a held control can always be let go.
        """
        s = self.live()
        queue = PanelQueue(s)
        limit = p.MAX_PENDING_INPUTS
        if release is not None and queue.held(release):
            limit = p.MAX_QUEUED_INPUTS
        if queue.pending() + cost > limit:
            raise Refused("limit_exceeded")
        action(s)
        return {"pending_inputs": queue.pending()}

    def _code(self, control):
        want = control.upper()
        for code, label in self.device.labels.items():
            if label.upper() == want:
                return code
        raise Refused("invalid_argument")

    def op_press(self, control, velocity=None):
        self.live()
        code = self._code(control)
        if velocity is None:
            return self._input(1, lambda s: s.press(code))
        if code not in self.device.pads:
            raise Refused("invalid_argument")
        channel = self.device.pads[code]
        return self._input(1, lambda s: s.model_panel.pad(channel, velocity))

    def op_release(self, control):
        self.live()
        code = self._code(control)
        return self._input(1, lambda s: s.release(code), release=code)

    def op_turn(self, encoder, detents):
        self.live()
        if isinstance(encoder, str):
            names = {v.upper(): k for k, v in self.device.encoder_labels.items()}
            if encoder.upper() not in names:
                raise Refused("invalid_argument")
            encoder = names[encoder.upper()]
        if self.device.encoder_channel(encoder) is None:
            raise Refused("invalid_argument")
        return self._input(abs(detents), lambda s: s.turn(encoder, detents, after_ms=0))

    def op_advance(self, ms):
        s = self.live()
        before = self.pcm_total
        s.run_ms(ms)
        self.collect()
        return {
            "emulated_ms": round(s.ms, 3),
            "frames": self.sequence,
            "pcm_frames": self.pcm_total - before,
            "halted": bool(s.halted),
        }

    def op_lcd(self):
        if self.session is None:
            raise Refused("invalid_state")
        ms, buf = self.frame()
        if buf is None or len(buf) != p.LCD_BYTES:
            raise Refused("invalid_state")
        return {
            "sequence": self.sequence,
            "emulated_ms": ms,
            "data": base64.b64encode(self.rows(buf)).decode(),
        }

    def op_leds(self):
        s = self.live()
        return {"lit": sorted(set(self.device.leds) & s.model_panel.lit())}

    def debug_machine(self):
        if self.session is None:
            raise Refused("invalid_state")
        if not self.debug:
            raise Refused("unsupported")
        return self.session.m

    def op_debug_registers(self):
        machine = self.debug_machine()
        from emu.snapshot import REGS

        register_ids = dict(REGS)
        return {name: machine.uc.reg_read(register_ids[name]) for name in p.DEBUG_REGISTERS}

    def op_debug_memory(self, address, size):
        machine = self.debug_machine()
        from emu.harness import SDRAM_WINDOW

        p.check_operation("debug_memory", {"address": address, "size": size})
        geometry = (p.DEBUG_DDR_START, p.DEBUG_DDR_END - p.DEBUG_DDR_START, SDRAM_WINDOW)
        if machine.ddr != geometry:
            raise Refused("unsupported")
        if not all(page in machine.mapped for page in machine._pages(address, size)):
            raise Refused("invalid_argument")
        data = machine.uc.mem_read(address, size)
        return {"data": base64.b64encode(data).decode("ascii")}

    def op_pcm(self, max_frames):
        if self.session is None:
            raise Refused("invalid_state")
        frames = min(max_frames, len(self.pcm) // 4)
        data = bytes(self.pcm[: frames * 4])
        del self.pcm[: frames * 4]
        start = self.pcm_total - frames - len(self.pcm) // 4
        return {
            "start_frame": start,
            "dropped": self.pcm_dropped,
            "data": base64.b64encode(data).decode(),
        }

    def op_stop(self):
        if self.persistent:
            from emu.bootstrap import check_initialised_card

            session = self.live()
            card = session.ev["esdhc"].card
            if self.card_path is None or card.path != self.card_path:
                raise RuntimeError("missing persistent +Drive")
            card.flush()
            if check_initialised_card(self.card_path):
                raise RuntimeError("persistent +Drive failed validation after flush")
        self.close()
        return {"stopped": True}

    def close(self):
        if self.session is not None:
            session, self.session = self.session, None
            session.close()


class PanelQueue:
    """Input still waiting in the pinned emu.modelboard.ModelPanel.

    The panel applies a key change every KEY_FRAMES scan frames, a pad change
    every PAD_FRAMES and one encoder transition per frame, so input queued
    faster than that stays in its per-control lists across advances. This
    reads those lists rather than counting requests. It checks their shape
    and raises RuntimeError, so a different pin fails closed as ``internal``.
    """

    def __init__(self, session):
        panel = session.model_panel
        keys = getattr(panel, "_key_want", None)
        pads = getattr(panel, "_pad_want", None)
        turns = getattr(panel, "_turns", None)
        if not (
            isinstance(keys, dict)
            and isinstance(pads, dict)
            and isinstance(turns, list)
            and all(isinstance(q, list) for q in (*keys.values(), *pads.values()))
            and all(type(t) is int for t in turns)
        ):
            raise RuntimeError("the pinned panel has no readable input queues")
        self.panel = panel
        self.device = session.device
        self.keys, self.pads, self.turns = keys, pads, turns
        # ModelPanel.turn queues two Gray-code transitions per count.
        self.per_detent = 2 * int(getattr(self.device, "encoder_counts", 1))

    def pending(self):
        """-> queued key and pad changes plus outstanding encoder detents."""
        changes = sum(map(len, self.keys.values())) + sum(map(len, self.pads.values()))
        detents = sum(-(-abs(t) // self.per_detent) for t in self.turns)
        return changes + detents

    def held(self, code):
        """-> True if the control's last wanted state is down."""
        dev = self.device
        if code in dev.pads:
            index = dev.pads[code]
            queued = self.pads.get(index)
            return bool(queued[-1] if queued else self.panel.pads[index])
        pos = dev.wire_for(code)
        if pos is None:
            return False
        queued = self.keys.get(tuple(pos))
        if queued:
            return bool(queued[-1])
        column, bit = pos
        return bool(self.panel.keys[column] >> bit & 1)


def pipe(fd):
    if fd < 3 or not stat.S_ISFIFO(os.fstat(fd).st_mode):
        raise RuntimeError("protocol descriptors must be inherited pipes")
    return fd


def main():
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    # End with the parent. Set before confinement, while prctl is allowed.
    ctypes.CDLL(None, use_errno=True).prctl(1, signal.SIGKILL, 0, 0, 0)
    if os.getppid() == 1:
        raise RuntimeError("parent already exited")
    work = Path.cwd()
    if (
        not sys.flags.isolated
        or work.parent != Path("/tmp")
        or not work.name.startswith(PREFIX)
        or len(sys.argv) != 4
        or sys.argv[1] not in p.MODES
    ):
        raise RuntimeError("use cycles_studio.adapter")
    cmd, reply = pipe(int(sys.argv[2])), pipe(int(sys.argv[3]))
    worker = None

    def term(signum, frame):
        if worker is None:
            raise Interrupted()
        worker.on_term(signum, frame)

    signal.signal(signal.SIGTERM, term)
    scratch = work / "guest"
    scratch.mkdir(mode=0o700)
    os.chdir(scratch)
    abi = confine([*read_rules(work), HERE], scratch)
    verify_runtime()
    if sys.argv[1] == "stock":
        copy = work / "input" / NAME
        if hashlib.sha256(copy.read_bytes()).hexdigest() != SHA:
            raise RuntimeError("private copy does not match the stock digest")
    execution = os.environ.get("CYCLES_WORKER_EXECUTION", "baseline")
    if execution not in p.EXECUTION_MODES or (sys.argv[1] == "probe" and execution != "baseline"):
        raise RuntimeError("invalid execution mode")
    storage = os.environ.get("CYCLES_WORKER_STORAGE", "disposable")
    if storage not in ("persistent", "disposable") or (
        sys.argv[1] == "probe" and storage != "disposable"
    ):
        raise RuntimeError("invalid storage mode")
    debug = os.environ.get("CYCLES_WORKER_DEBUG", "0")
    if debug not in ("0", "1") or (
        debug == "1" and (sys.argv[1], execution, storage) != ("stock", "baseline", "disposable")
    ):
        raise RuntimeError("invalid debugger mode")
    worker = Worker(
        sys.argv[1],
        cmd,
        reply,
        abi,
        execution,
        persistent=storage == "persistent",
        debug=debug == "1",
    )
    try:
        worker.serve()
    except (Interrupted, BrokenPipeError):
        pass
    finally:
        worker.close()


if __name__ == "__main__":
    main()
