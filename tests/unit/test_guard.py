import subprocess
import tempfile
import unittest
from pathlib import Path

from scripts.guard import LIMIT, staged, violation


class GuardTests(unittest.TestCase):
    def test_blocked_names(self):
        for name in [
            "stock.SYX",
            "plusdrive.img",
            "old.snap.txt",
            "fw.bin",
            "firmware/a.md",
            "sections/data.txt",
            "snapshots/one.py",
            ".cycles/README.md",
            "session.zip",
            "assets/front.png",
            "original.syx.bak",
        ]:
            with self.subTest(name=name):
                self.assertIsNotNone(violation(Path(name), b"sample"))

    def test_disguised_payloads(self):
        for payload in (
            bytes.fromhex("f000203c"),
            b"ELE3foo",
            b"abcdefghELE3",
            b"\0",
            b"version https://git-lfs.github.com/spec/v1",
            b"Z" * 520,
            b" " * (LIMIT + 1),
            b"\xff",
        ):
            self.assertIsNotNone(violation(Path("note.md"), payload))

    def test_normal_text(self):
        self.assertIsNone(violation(Path("docs/guide.md"), "Örnek .syx".encode()))

    def test_index_and_worktree_can_differ(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()

            def git(*args):
                subprocess.run(["git", *args], check=True, cwd=root, capture_output=True)

            git("init", "-q")
            (root / ".gitignore").write_text("*.img\n")
            (root / "test.img").write_bytes(b"dummy")
            (root / "log.md").write_bytes(b"\0")
            (root / "link").symlink_to("log.md")
            git("add", "-f", "test.img", "log.md", "link", ".gitignore")
            (root / "log.md").write_text("innocent working copy")
            issues = {str(p) for p, reason in staged(root) if reason}
            self.assertEqual(issues, {"test.img", "log.md", "link"})
