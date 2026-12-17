#!/usr/bin/env python3
"""Validate only stock Model:Cycles 1.13 in a disposable Linux worker."""

import argparse
import hashlib
import io
import json
import os
import subprocess
import sys
import tempfile
import zipfile
import zlib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PYTHON = ROOT / ".cycles/digiemu/.venv/bin/python"
NAME = "model-cycles_OS1.13.syx"
SHA = "44fe586269631a0ca7da25a3383fc6733c314809505fc3cc52f1e0ed9800640c"
SIZE = 890016


def stock_bytes(source):
    if source.is_symlink() or not source.is_file() or source.stat().st_size > 8 * 1024**2:
        raise ValueError("Expected a regular local .syx or official ZIP")
    data = source.read_bytes()
    original = hashlib.sha256(data).digest()
    if source.suffix.lower() == ".zip":
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            entries = [e for e in z.infolist() if e.filename.lower().endswith(".syx")]
            if len(entries) != 1 or entries[0].filename != NAME or entries[0].file_size != SIZE:
                raise ValueError("Expected one stock 1.13 firmware entry")
            data = z.read(entries[0])
    elif source.suffix.lower() != ".syx":
        raise ValueError("Expected .syx or .zip")
    if len(data) != SIZE or hashlib.sha256(data).hexdigest() != SHA:
        raise ValueError("Unverified firmware. Only stock Model:Cycles OS 1.13 is accepted")
    return data, original


def markdown(report):
    """Render aggregate evidence only. No paths, firmware or worker logs."""
    status = "PASS" if report["passed"] else "FAIL"
    mode = report.get("mode", "stock")
    lines = [f"# Cycles Studio P02 {mode} · {status}", ""]
    if mode == "probe":
        lines.append("Isolation and CPU compatibility only. No firmware was executed.")
    elif report.get("boot_violations") == [3, 3] and report["checks"]["stock_signature"]:
        lines.append("Standalone strict mode flagged the three expected stock FlexBus writes.")
    lines.extend(["", "| Measurement | Value |", "| --- | --- |"])

    def rows(fields, prefix=""):
        for name, value in sorted(fields.items()):
            key = prefix + name.replace("_", " ")
            if isinstance(value, dict):
                rows(value, key + " / ")
            else:
                lines.append(f"| {key} | `{json.dumps(value)}` |")

    rows(report)
    return "\n".join(lines)


def run(work, source):
    folder = work / "input"
    folder.mkdir(mode=0o700)
    if source:
        data, before = stock_bytes(source)
        copy = folder / NAME
        copy.write_bytes(data)
        copy.chmod(0o400)
    if not PYTHON.is_file():
        raise RuntimeError("Missing P01 runtime. Run scripts/setup.py first")
    env = dict(HOME=str(work / "guest"), TMPDIR=str(work / "guest"), LANG="C.UTF-8")
    try:
        with (work / "worker.log").open("xb") as log:
            proc = subprocess.run(
                [
                    PYTHON,
                    "-IBu",
                    ROOT / "scripts/stock_worker.py",
                    "validate" if source else "probe",
                ],
                cwd=work,
                env=env,
                stdin=subprocess.DEVNULL,
                stdout=log,
                stderr=log,
                timeout=1800,
                close_fds=True,
            )
        result = work / "guest/result.json"
        if proc.returncode or not result.is_file():
            phase = "startup"
            for line in (work / "worker.log").read_bytes().splitlines():
                if line.startswith(b"P02: ") and line[5:] in (
                    b"isolation",
                    b"runtime",
                    b"baseline",
                    b"repeat",
                    b"transport",
                    b"storage",
                ):
                    phase = line[5:].decode()
            raise RuntimeError(
                f"Worker stopped during {phase} (exit {proc.returncode}). See SETUP.md"
            )
        report = json.loads(result.read_text())
    finally:
        if source and (
            hashlib.sha256(source.read_bytes()).digest() != before
            or hashlib.sha256(copy.read_bytes()).hexdigest() != SHA
        ):
            raise RuntimeError("Input integrity changed")
    if source:
        report["original_unchanged"] = True
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--firmware", type=Path)
    mode.add_argument("--probe", action="store_true")
    parser.add_argument("--markdown", action="store_true", help="emit Markdown instead of JSON")
    args = parser.parse_args()
    os.umask(0o077)
    try:
        with tempfile.TemporaryDirectory(prefix="cycles-p02-", dir="/tmp") as tmp:
            report = run(Path(tmp), args.firmware)
    except (
        ValueError,
        RuntimeError,
        OSError,
        zipfile.BadZipFile,
        zlib.error,
        subprocess.TimeoutExpired,
    ) as exc:
        print("Blocked:", exc, file=sys.stderr)
        return 2
    print(markdown(report) if args.markdown else json.dumps(report, indent=2, sort_keys=True))
    return 0 if report.get("passed") is True else 1


if __name__ == "__main__":
    sys.exit(main())
