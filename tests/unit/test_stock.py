import struct
import tempfile
import unittest
import zipfile
from pathlib import Path

from scripts.stock import NAME, SIZE, markdown, stock_bytes
from scripts.stock_session import EXPECTED, audio, stock_signature


class InputTests(unittest.TestCase):
    def setUp(self):
        parent = tempfile.TemporaryDirectory()
        self.addCleanup(parent.cleanup)
        self.root = Path(parent.name)

    def test_wrong_hash_is_rejected_without_writing(self):
        source = self.root / NAME
        source.write_bytes(bytes(SIZE))
        source.chmod(0o400)
        with self.assertRaisesRegex(ValueError, "Unverified"):
            stock_bytes(source)
        self.assertEqual(source.read_bytes(), bytes(SIZE))
        self.assertEqual(source.stat().st_mode & 0o777, 0o400)

    def test_missing_and_link_rejected(self):
        source = self.root / NAME
        with self.assertRaises(ValueError):
            stock_bytes(source)
        real = self.root / "other.syx"
        real.touch()
        source.symlink_to(real)
        with self.assertRaisesRegex(ValueError, "regular"):
            stock_bytes(source)

    def test_zip_is_never_extracted(self):
        source = self.root / "stock.zip"
        for names in ([NAME], ["../" + NAME], [NAME, "second.SYX"]):
            with self.subTest(names=names):
                with zipfile.ZipFile(source, "w", zipfile.ZIP_DEFLATED) as z:
                    for name in names:
                        z.writestr(name, bytes(SIZE))
                with self.assertRaisesRegex(
                    ValueError, "Unverified" if names == [NAME] else "entry"
                ):
                    stock_bytes(source)
                self.assertEqual(list(self.root.iterdir()), [source])


class EvidenceTests(unittest.TestCase):
    def test_report_distinguishes_probe_and_failure(self):
        self.assertIn("No firmware", markdown(dict(mode="probe", passed=True)))
        failed = markdown(dict(passed=False, checks={"storage": False}))
        self.assertIn("FAIL", failed)
        self.assertIn("checks / storage | `false`", failed)

    def test_pcm_peaks_and_incomplete_frame(self):
        data = struct.pack("<hhhh", -32768, 0, 110, 850)
        self.assertEqual(audio(data), {"frames": 2, "peaks": [32768, 850]})
        for bad in (b"", data[:-1]):
            with self.assertRaises(ValueError):
                audio(bad)

    def test_matching_new_violations_never_become_baseline(self):
        stages = {k: {"passed": True} for k in ("container", "prepare", "bootloader", "run")}
        stages["run"]["facts"] = {"violations": []}
        findings = [
            dict(kind="memory", stage="ladder", what=text, in_stock=True) for text in EXPECTED
        ]
        stages["boot"] = dict(skipped=None, errors=[], facts={"violations": findings})
        repeat = dict(stages=stages, passed=True)
        self.assertTrue(stock_signature(repeat, True))
        findings.append(dict(kind="memory", what="unexpected", in_stock=True))
        self.assertFalse(stock_signature(repeat, True))
        findings.pop()
        stages["run"]["facts"]["violations"].append(findings[0])
        self.assertFalse(stock_signature(repeat, True))
