#!/usr/bin/env python3
"""Run the unmodified upstream tests in a fresh, firmware-free source tree."""

import argparse
import tempfile
import zipfile
from pathlib import Path

from setup import ROOT, STATE, run, source, wheels


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--offline", type=Path, help="use the source ZIP and metadata wheel here")
    args = parser.parse_args()
    run("bash", ROOT / "scripts/check.sh", "smoke")
    python = STATE / "digiemu/.venv/bin/python"
    with tempfile.TemporaryDirectory(prefix="cycles-tests-", dir="/tmp") as tmp:
        workspace = Path(tmp)
        src = source("digiemu", workspace, args.offline)
        # The Windows/macOS specs look up license files via importlib.metadata.
        # Expose the real distribution records alone on the test runner's path.
        (wheel,) = wheels(src, workspace, args.offline, ("python-rtmidi",))
        with zipfile.ZipFile(wheel) as z:
            for item in ("METADATA", "RECORD", "LICENSE.md", "WHEEL"):
                z.extract("python_rtmidi-1.5.8.dist-info/" + item, src / "tests")
        env = dict(
            PATH="/usr/bin:/bin",
            LANG="C.UTF-8",
            HOME=tmp,
            TMPDIR=tmp,
            PYTHON=str(python),
            PYTHONNOUSERSITE="1",
            PYTHONPATH="tests",
            GIT_CEILING_DIRECTORIES=tmp,
        )
        run(
            python,
            "-c",
            "from importlib.util import find_spec; assert not find_spec('rtmidi')",
            env=env,
            cwd=src,
        )
        run("bash", "tools/ci/run-tests.sh", python, cwd=src, env=env)


if __name__ == "__main__":
    main()
