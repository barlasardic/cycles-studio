"""Stock-only assertions. Never persist guest buffers or emulator diagnostics."""

import hashlib
import os
import shutil
from contextlib import closing
from pathlib import Path

# The strict evaluator flags all three on an unpaired stock boot. Require
# precisely these diagnostics on BOTH cold boots, never auto-bless new ones.
EXPECTED = [
    f"write of 4 byte(s) at 0x{address:08x}: FlexBus space with no chip select configured: "
    "the bus monitor ends it with a bus error"
    for address in (0, 16, 32)
]


def stock_signature(report, repeat):
    stages = report["stages"]
    boot = stages["boot"]
    violations = boot["facts"]["violations"]
    return (
        all(stages[k]["passed"] for k in ("container", "prepare", "bootloader", "run"))
        and boot["skipped"] is None
        and [v["what"] for v in violations] == EXPECTED
        and all(
            v["kind"] == "memory" and v["stage"] == "ladder" and v["in_stock"] == repeat
            for v in violations
        )
        and boot["errors"] == ([] if repeat else ["memory: " + text for text in EXPECTED])
        and not stages["run"]["facts"]["violations"]
        and report["passed"] == repeat
    )


def audio(data):
    if not data or len(data) % 4:
        raise ValueError("Missing or incomplete stereo frames")
    words = memoryview(data).cast("h")
    return {"frames": len(data) // 4, "peaks": [max(map(abs, words[i::2])) for i in (0, 1)]}


def digest(path):
    with open(path, "rb") as f:
        return hashlib.file_digest(f, "sha256").digest()


def session(paths, dev):
    from emu.session import Session

    os.environ.update(paths.env())
    return closing(Session(paths.gui, paths.syx, ddr=dev.ddr_bytes))


def transport(paths, dev):
    def lit(s):
        leds = s.model_panel.lit()
        return {key for led, key in dev.leds.items() if led in leds}

    with session(paths, dev) as s:
        s.run_ms(900)
        idle = audio(bytes(s.pcm))
        start = len(s.pcm)
        s.tap(s.code("T1"), 120, 700)
        pad = audio(s.pcm[start:])
        start = len(s.pcm)
        s.tap(s.code("PLAY"), 100, 0)
        trigs = []
        play = 0
        for _ in range(40):
            s.run_ms(50)
            keys = lit(s)
            play += s.code("PLAY") in keys
            steps = sorted(keys.intersection(range(16, 32)))
            if len(steps) == 1 and trigs[-1:] != steps:
                trigs.extend(steps)
        playback = audio(s.pcm[start:])
        s.tap(s.code("STOP"))
        stopped = s.code("STOP") in lit(s) and s.code("PLAY") not in lit(s)
        ordered = all(b == 16 + (a - 15) % 16 for a, b in zip(trigs, trigs[1:], strict=False))
        rate = s.audio_cfg["rate"]
        return dict(
            rate_hz=rate,
            idle=idle,
            pad=pad,
            playback=playback,
            distinct_steps=len(set(trigs)),
            ordered=ordered,
            play_samples=play,
            stopped=stopped,
            passed=not s.halted
            and rate == 48000
            and not any(idle["peaks"])
            and min(pad["peaks"]) > 0
            and min(playback["peaks"]) > 0
            and playback["frames"] >= rate * 2
            and play == 40
            and stopped
            and ordered
            and len(set(trigs)) == 16,
        )


def slot(s):
    """Open Project Manager and inspect the second slot without writing it."""
    from emu import panel

    def screen():
        buf = s.screen_at(s.ms)
        if s.halted or not buf:
            raise RuntimeError("Project menu unavailable")
        return len(panel.lit(buf))

    s.run_ms(900)
    s.tap(s.code("SETTINGS"))
    s.turn(4, 1, 300)
    s.tap(s.code("PITCH"))
    opened = screen()
    s.turn(4, 1, 300)
    selected = screen()
    s.tap(s.code("PITCH"))
    return [opened, selected, screen()]


def storage(source, scratch, paths, dev):
    from emu import bootstrap as bs
    from emu import fwcheck

    # Fingerprints measured on 1.13 in three successive menu states. An
    # occupied slot offers extra actions. Check these before pressing Save.
    empty = [4333, 4601, 4187]
    occupied = [4379, 4555, 3743]
    before = digest(paths.card)
    clone = scratch / "working"
    # Copy contents only. copytree also sets directory timestamps by
    # pathname, which this worker deliberately forbids.
    for item in Path(paths.root).rglob("*"):
        if item.is_file():
            dest = clone / item.relative_to(paths.root)
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(item, dest)
    copy = bs.FirmwarePaths(str(clone), source.name, fwcheck._devices_dir())
    with session(copy, dev) as s:
        original = slot(s)
        card = s.ev["esdhc"].card
        if original != empty or card.overlay:
            return dict(passed=False, failure="expected empty disposable slot")
        s.tap(s.code("PITCH"))
        s.run_ms(1800)
        written = len(card.overlay)
        if not written or s.halted:
            return dict(passed=False, failure="no completed save")
        card.flush()
    changed = digest(copy.card) != before
    fresh, _ = fwcheck.prepare(str(source), str(scratch), role="reopen")
    # Only the card crosses the boundary. No cached RAM or resume image.
    os.rename(copy.card, fresh.card)
    bs.first_run(fresh, options={"ddr": dev.ddr_bytes})
    mounted = bs.accept_settled(fresh, dev.firmwares[0].acceptance, first_boot=False)
    with session(fresh, dev) as s:
        reopened = slot(s)
    with session(paths, dev) as s:
        restored = slot(s)
    rollback = restored == empty and digest(paths.card) == before
    return dict(
        overlay_bytes=written,
        changed=changed,
        reopened=reopened == occupied,
        rollback=rollback,
        passed=bool(
            changed and reopened == occupied and rollback and mounted["ram"]["mounted_u32"] == 1
        ),
    )


def evaluate(source, scratch, abi, reports, runs):
    from emu import bootstrap as bs
    from emu import device, fwcheck, fwcompare, panel
    from stock import SHA

    dev, fw = device.identify(str(source), fwcheck._devices_dir())
    checks = {}
    summary = dict(
        mode="stock",
        landlock_abi=abi,
        firmware_sha256=SHA,
        checks=checks,
        upstream_passed=[report["passed"] for report in reports],
        boot_seconds=[r["stages"]["boot"]["seconds"] for r in reports],
        boot_violations=[len(r["stages"]["boot"]["facts"]["violations"]) for r in reports],
        sys_ex_checksums_verified=False,
        run_unmodelled=[r["stages"]["run"]["facts"]["unmodelled_peripherals"] for r in reports],
        tour_lcd_changes=[len(r.frames) for r in runs],
    )
    checks["stock_signature"] = all(stock_signature(r, i == 1) for i, r in enumerate(reports))
    checks["identical"] = fwcompare.compare(*runs)["identical"]
    homes = []
    for i, role in enumerate(("baseline", "repeat")):
        folder = scratch / role / ("mc-" + SHA[:10])
        paths = bs.FirmwarePaths(str(folder), source.name, fwcheck._devices_dir())
        homes.append(paths)
        acceptance = bs.accept_settled(paths, fw.acceptance, first_boot=True)
        checks[role + "_mounted"] = (
            acceptance["card"] == "ok" and acceptance["ram"]["mounted_u32"] == 1
        )
        run = runs[i]
        checks[role + "_tour"] = bool(
            not run.halted
            and run.rate == 48000
            and run.pcm
            and set(run.screens)
            == {"start", "machine", "before_turn", "decay", "pad", "playing", "stopped"}
            and all(buf and 0 < len(panel.lit(buf)) < 8192 for buf in run.screens.values())
        )
    screens = runs[0].screens
    for label, a, b in (("key", "start", "machine"), ("encoder", "before_turn", "decay")):
        pixels, _ = fwcompare.pixel_diff(screens.get(a), screens.get(b))
        summary[label + "_pixels_changed"] = pixels
        checks[label] = bool(pixels and pixels > 0)
    summary["tour_audio"] = audio(runs[0].pcm)
    print("P02: transport")
    summary["transport"] = transport(homes[0], dev)
    checks["transport"] = summary["transport"]["passed"]
    print("P02: storage")
    summary["storage"] = storage(source, scratch, homes[0], dev)
    checks["storage"] = summary["storage"]["passed"]
    summary["passed"] = all(checks.values())
    return summary
