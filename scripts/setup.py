#!/usr/bin/env python3
"""Reproduce the pinned x86-64 Linux worker without firmware or MIDI."""

import argparse
import hashlib
import os
import platform
import shutil
import subprocess
import sys
import tempfile
import tomllib
import urllib.request
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
STATE = ROOT / ".cycles"
PINS = tomllib.loads((ROOT / "third_party/pins.toml").read_text())


def run(*cmd, **kwargs):
    print("+", *cmd, flush=True)
    subprocess.run(cmd, check=True, stdin=subprocess.DEVNULL, **kwargs)


def check_hash(path, expected):
    with path.open("rb") as file:
        if hashlib.file_digest(file, "sha256").hexdigest() != expected:
            raise ValueError(f"SHA-256 mismatch for {path.name}")


def fetch(url, dest, offline, digest):
    if offline:
        shutil.copyfile(offline / dest.name, dest)
    else:
        with urllib.request.urlopen(url, timeout=120) as response, dest.open("xb") as out:
            shutil.copyfileobj(response, out)
    check_hash(dest, digest)


def source(name, workspace, offline):
    pin = PINS[name]
    folder = name + "-" + pin["tag"].removeprefix("v")
    archive = workspace / (folder + ".zip")
    url = f"https://github.com/{pin['repo']}/archive/refs/tags/{pin['tag']}.zip"
    fetch(url, archive, offline, pin["sha256"])
    with zipfile.ZipFile(archive) as z:
        if z.comment.decode() != pin["commit"]:
            raise ValueError(f"Wrong commit for {name}")
    # unzip preserves executable modes, including qemu/configure.
    run("unzip", "-q", archive, "-d", workspace)
    return workspace / folder


def wheels(src, workspace, offline, names):
    lock = tomllib.loads((src / "uv.lock").read_text())
    for name in names:
        (package,) = [p for p in lock["package"] if p["name"] == name]
        (wheel,) = [
            w
            for w in package["wheels"]
            if "manylinux" in w["url"]
            and "x86_64" in w["url"]
            and ("cp312-" in w["url"] or name != "python-rtmidi")
        ]
        path = workspace / wheel["url"].rsplit("/", 1)[1]
        fetch(wheel["url"], path, offline, wheel["hash"].removeprefix("sha256:"))
        yield path


def build(src, unicorn, python, env):
    installer = (src / "tools/install-patched-unicorn.sh").read_text()
    # The pinned ZIP has already passed both
    # SHA-256 and commit checks. Preserve all upstream patch and ABI checks.
    start = installer.index("git clone --quiet")
    end = installer.index('for p in "${patches[@]}"', start)
    if PINS["unicorn"]["commit"] not in installer[:start]:
        raise ValueError("Installer and Unicorn pins differ")
    with tempfile.NamedTemporaryFile(mode="w", dir=src / "tools", suffix=".sh") as script:
        # GCC embeds __FILE__ in diagnostics. Map the random build prefix to a stable path.
        script.write(
            installer[:start]
            + 'cp -a "$UC_SOURCE" "$work/src"\n'
            + 'export CFLAGS="-ffile-prefix-map=$work=/usr/src/unicorn"\n'
            + installer[end:]
        )
        script.flush()
        run("bash", script.name, cwd=src, env=dict(env, UC_SOURCE=str(unicorn), PYTHON=str(python)))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--offline", type=Path, help="directory with pinned ZIPs and wheels")
    parser.add_argument("--python", default=PINS["python"], help="uv interpreter request or path")
    args = parser.parse_args()
    if (sys.platform, platform.machine()) != ("linux", "x86_64"):
        sys.exit("Requires x86-64 Linux")
    for tool in ("uv", "unzip", "bash", "git", "cmake", "cc", "make", "shasum", "awk"):
        if not shutil.which(tool):
            sys.exit(f"Missing build tool {tool}")
    if subprocess.check_output(["uv", "--version"], text=True).split()[1] != PINS["uv"]:
        sys.exit(f"Expected uv {PINS['uv']}")
    os.umask(0o077)
    STATE.mkdir(mode=0o700, exist_ok=True)
    dest = STATE / "digiemu"
    if dest.exists() or dest.is_symlink():
        sys.exit(f"Refusing to overwrite {dest}. Move the existing runtime aside first.")
    env = dict(
        PATH=os.environ["PATH"],
        HOME=str(STATE),
        LANG="C.UTF-8",
        UV_CACHE_DIR=str(STATE / "cache"),
        UV_PYTHON_INSTALL_DIR=str(STATE / "managed"),
        UV_NO_CONFIG="1",
        UV_LINK_MODE="copy",
        CMAKE_BUILD_PARALLEL_LEVEL="4",
        GIT_CEILING_DIRECTORIES=str(STATE),
        PYTHONNOUSERSITE="1",
    )
    if args.offline:
        env["UV_OFFLINE"] = "1"
    with tempfile.TemporaryDirectory(dir=STATE) as tmp:
        workspace = Path(tmp)
        src = source("digiemu", workspace, args.offline)
        unicorn = source("unicorn", workspace, args.offline)
        packages = list(wheels(src, workspace, args.offline, ("unicorn", "capstone", "pypcode")))
        # Create the environment at its final path so venv shebangs are valid.
        src.rename(dest)
        python = dest / ".venv/bin/python"
        run("uv", "venv", "--python", args.python, dest / ".venv", env=env)
        run(
            python,
            "-c",
            f"import platform, tkinter; assert platform.python_version() == '{PINS['python']}'",
            env=env,
        )
        run(
            "uv",
            "pip",
            "install",
            "--offline",
            "--no-index",
            "--no-deps",
            "--python",
            python,
            *packages,
            env=env,
        )
        build(dest, unicorn, python, env)
        run("bash", ROOT / "scripts/check.sh", "smoke", env=env)


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, subprocess.CalledProcessError) as exc:
        sys.exit(f"setup failed: {exc}")
