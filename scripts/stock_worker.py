"""Private entry point for the confined stock worker. Use stock.py."""

import hashlib
import importlib.util
import json
import os
import resource
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
EMU = ROOT / ".cycles/digiemu"
RUNTIME = "eb16f2a53e5740ec2ff768db5305301b958b586b7a39120ba090d797865786c8"
sys.path.insert(0, str(HERE))
from isolation import confine  # noqa: E402


def read_rules(work):
    """Directories the confined worker may read. Shared with the P03 worker."""
    read = [EMU]
    read += [Path(sys.base_prefix) / "lib", HERE, work / "input", Path("/usr/lib/x86_64-linux-gnu")]
    return read


def verify_runtime():
    """Check the interpreter, pinned digiemu sources and patched Unicorn."""
    if sys.version_info[:3] != (3, 12, 14):
        raise RuntimeError("Unexpected Python version")
    digest = hashlib.sha256()
    for path in sorted([*(EMU / "emu").rglob("*.py"), *(EMU / "devices").glob("*.toml")]):
        digest.update(
            str(path.relative_to(EMU)).encode() + b"\0" + hashlib.sha256(path.read_bytes()).digest()
        )
    if digest.hexdigest() != RUNTIME:
        raise RuntimeError("Unexpected digiemu modules or device profiles")
    sys.path.insert(0, str(EMU))
    if importlib.util.find_spec("rtmidi") is not None:
        raise RuntimeError("rtmidi must be absent")
    from emu import unicorn_compat

    unicorn_compat.require_compatible_unicorn()


def patch_card_timestamps():
    from emu import esdhc

    # The upstream card flush stamps its image twice. Landlock does not govern
    # path-based timestamp changes. Require a writable, confined descriptor.
    class CardOS:
        def __getattr__(self, name):
            return getattr(os, name)

        @staticmethod
        def utime(path):
            with open(path, "r+b") as image:
                os.utime(image.fileno())

    esdhc.os = CardOS()


def main():
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    work = Path.cwd()
    if (
        not sys.flags.isolated
        or work.parent != Path("/tmp")
        or not work.name.startswith("cycles-p02-")
    ):
        raise RuntimeError("use scripts/stock.py")
    scratch = work / "guest"
    scratch.mkdir(mode=0o700)
    os.chdir(scratch)
    print("P02: isolation")
    abi = confine(read_rules(work), scratch)
    print("P02: runtime")
    verify_runtime()
    print("Confinement probes passed, Landlock ABI", abi, flush=True)
    result = scratch / "result.json"
    if sys.argv[1] == "probe":
        result.write_text(json.dumps(dict(mode="probe", landlock_abi=abi, passed=True)))
        return
    patch_card_timestamps()
    from stock_checks import validate

    report = validate(work / "input/model-cycles_OS1.13.syx", scratch, abi)
    result.write_text(json.dumps(report))


if __name__ == "__main__":
    main()
