#!/usr/bin/env python3
"""Check actual index blobs, including forced additions. Fail closed outside Git."""

import argparse
import os
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LIMIT = 1024 * 1024
PRIVATE = set(
    """
.cycles .venv firmware firmwares sections extracted snapshots storage sessions
portable checks reports out private plusdrive images dumps recordings
""".split()
)
TEXT = {".py", ".md", ".sh", ".toml", ".yaml", ".yml", ".txt", ".lock"}
SPECIAL = {"LICENSE", "NOTICE", ".gitignore", ".gitkeep", ".python-version"}
DENY = re.compile(
    r"\.(syx|bin|elf|rom|img|snap|snapshot|dump|raw|elemod|hex|pcm|wav|mp3|flac|zip|tar|gz)"
    r"(\.|$)",
    re.I,
)
ENCODED = re.compile(rb"[a-zA-Z0-9+/]{512,}|(?:0x[\da-fA-F]{2}[, ]+){64,}")


def violation(path, data):
    if PRIVATE.intersection(p.casefold() for p in path.parts):
        return "private directory"
    if DENY.search(path.name) or (path.name not in SPECIAL and path.suffix.lower() not in TEXT):
        return "unapproved filename"
    if len(data) > LIMIT:
        return "over 1 MiB"
    if data.startswith((b"ELE3", b"version https://git-lfs.github.com/spec/")):
        return "container or LFS pointer"
    if b"\xf0\x00\x20\x3c" in data or data[8:12] == b"ELE3":
        return "firmware signature"
    if re.search(rb"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", data) or ENCODED.search(data):
        return "binary or encoded payload"
    try:
        data.decode("utf-8")
    except UnicodeDecodeError:
        return "non-UTF-8 data"
    return None


def git(root, *args):
    return subprocess.check_output(["git", *args], cwd=root)


def staged(root):
    if Path(os.fsdecode(git(root, "rev-parse", "--show-toplevel").strip())).resolve() != root:
        raise ValueError("Run at the Cycles Studio Git root")
    for row in git(root, "ls-files", "--stage", "-z").split(b"\0"):
        if not row:
            continue
        fields, name = row.split(b"\t", 1)
        mode, oid, stage = fields.split()
        path = Path(os.fsdecode(name))
        if mode not in (b"100644", b"100755") or stage != b"0":
            yield path, "link, submodule or unresolved entry"
        elif int(git(root, "cat-file", "-s", oid)) > LIMIT:
            yield path, "over 1 MiB"
        else:
            yield path, violation(path, git(root, "cat-file", "blob", oid))


def worktree(root):
    for folder, dirs, files in os.walk(root):
        base = Path(folder)
        if base == root:
            dirs[:] = sorted(
                set(dirs)
                - {
                    ".git",
                    ".cycles",
                    ".ruff_cache",
                    ".pytest_cache",
                    ".venv",
                    ".agents",
                    ".aws",
                    ".codex",
                }
            )
        for name in dirs.copy():
            if (base / name).is_symlink():
                yield (base / name).relative_to(root), "symlink"
                dirs.remove(name)
            elif name == "__pycache__":
                dirs.remove(name)
        for name in files:
            file = base / name
            path = file.relative_to(root)
            if file.is_symlink() or not file.is_file():
                yield path, "non-regular file"
            else:
                with file.open("rb") as stream:
                    yield path, violation(path, stream.read(LIMIT + 1))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--worktree", action="store_true", help="local source scan without Git")
    scan = worktree if parser.parse_args().worktree else staged
    count = rejected = 0
    for path, reason in scan(ROOT):
        count += 1
        if reason:
            print(f"{str(path)!r} rejected ({reason})", file=sys.stderr)
            rejected += 1
    print(f"{scan.__name__} guard checked {count} files, rejected {rejected}")
    return int(bool(rejected) or not count)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (OSError, ValueError, subprocess.CalledProcessError) as exc:
        sys.exit(f"Guard unavailable: {exc}")
