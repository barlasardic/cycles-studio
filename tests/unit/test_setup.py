import hashlib
import tempfile
import unittest
from pathlib import Path

from scripts.setup import PINS, ROOT, fetch


class SetupTests(unittest.TestCase):
    def test_pins(self):
        self.assertEqual((ROOT / ".python-version").read_text().strip(), PINS["python"])
        for project in ("digiemu", "unicorn"):
            self.assertRegex(PINS[project]["commit"], "^[0-9a-f]{40}$")
            self.assertRegex(PINS[project]["sha256"], "^[0-9a-f]{64}$")

    def test_offline_integrity(self):
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder)
            cache = base / "input"
            cache.mkdir()
            payload = cache / "archive.zip"
            payload.write_bytes(b"synthetic")
            digest = hashlib.sha256(payload.read_bytes()).hexdigest()
            fetch("", base / payload.name, cache, digest)
            payload.write_bytes(b"tampered")
            with self.assertRaisesRegex(ValueError, "SHA-256"):
                fetch("", base / payload.name, cache, digest)
