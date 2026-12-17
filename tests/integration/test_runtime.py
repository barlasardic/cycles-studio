import json
import os
import subprocess
import sys
import unittest

from scripts.setup import ROOT, STATE

WORKER = STATE / "digiemu"
PYTHON = WORKER / ".venv/bin/python"


@unittest.skipUnless(PYTHON.is_file(), "P01 runtime absent, run setup.py")
class RuntimeTests(unittest.TestCase):
    def test_compatibility_and_empty_home(self):
        subprocess.run(["bash", ROOT / "scripts/check.sh", "smoke"], check=True)

    def test_model_profile_and_panel_scan(self):
        code = """
from emu import device, modelboard, native, ssi

dev = device.load('devices/model-cycles.toml')
assert dev.name == 'Model:Cycles' and dev.firmwares[0].version == '1.13'
assert dev.firmwares[0].sha256 == '44fe586269631a0ca7da25a3383fc6733c314809505fc3cc52f1e0ed9800640c'
assert dev.ddr_bytes == 128 * 1024**2
assert dev.audio['rate'] == 48000
profile = ssi.PROFILES[dev.audio['ssi_profile']]
assert profile.tx_chan == 50 and profile.rx_chan is None
assert native.options_supported() != 0
panel = modelboard.ModelPanel()
column, bit = dev.exceptions[10]
assert dev.labels[10] == 'PLAY' and column == 0
panel.key(column, bit, True)
panel.on_data_write(1)
assert panel.on_data_read() & (1 << bit)
"""
        subprocess.run(
            [PYTHON, "-c", code],
            cwd=WORKER,
            check=True,
            env={"PATH": "/usr/bin:/bin", "PYTHONNOUSERSITE": "1"},
        )


class FirmwareBoundary(unittest.TestCase):
    @unittest.skipUnless(PYTHON.is_file(), "P01 runtime absent")
    def test_isolation(self):
        out = subprocess.check_output([sys.executable, ROOT / "scripts/stock.py", "--probe"])
        report = json.loads(out)
        self.assertEqual(report["mode"], "probe")
        self.assertGreaterEqual(report["landlock_abi"], 5)
        self.assertTrue(report["passed"])

    @unittest.skipUnless(os.getenv("CYCLES_STOCK"), "P02 requires local OS 1.13 via CYCLES_STOCK")
    def test_stock_boot(self):
        proc = subprocess.run(
            [sys.executable, ROOT / "scripts/stock.py", "--firmware", os.environ["CYCLES_STOCK"]],
            stdout=subprocess.PIPE,
            text=True,
        )
        self.assertEqual(proc.returncode, 0, proc.stdout)
        report = json.loads(proc.stdout)
        self.assertTrue(report["passed"])
        self.assertEqual(report["mode"], "stock")
        self.assertTrue(report["original_unchanged"])
        self.assertTrue(report["checks"]["identical"])
        self.assertTrue(report["checks"]["stock_signature"])
        self.assertTrue(report["storage"]["rollback"])
        self.assertTrue(report["storage"]["reopened"])
        self.assertEqual(report["transport"]["distinct_steps"], 16)
