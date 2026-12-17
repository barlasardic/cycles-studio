"""Opt-in stock +Drive persistence evidence through the confined adapter.

The guest is operated only through its own controls. LCD pixel counts identify
menu screens of OS 1.13, and trig LEDs show the steps of the active pattern.
"""

import os
import sys
import tempfile
import unittest
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from cycles_studio import adapter, errors  # noqa: E402
from cycles_studio.panel import read_profile  # noqa: E402
from cycles_studio.storage import DriveStore  # noqa: E402

STOCK = os.environ.get("CYCLES_STOCK")
VERIFY = os.environ.get("CYCLES_VERIFY_STORAGE") == "1"


# Lit LCD pixels after SETTINGS, Project, the project list, slot 02 and its menu.
EMPTY = [3676, 3670, 4333, 4601, 4187]
SAVED = [3676, 3670, 4403, 4531, 3743]
# "Save" selected, the name editor, "Save project as …?" and "Save OK".
SAVING = [4191, 4069, 2719, 4068]
LOADED = [4070]
EDITED = ["2", "4", "7"]


@unittest.skipUnless(STOCK and VERIFY, "set CYCLES_STOCK and CYCLES_VERIFY_STORAGE=1")
@unittest.skipUnless(adapter.PYTHON.is_file(), "P01 runtime absent")
class StockStorage(unittest.TestCase):
    def setUp(self):
        self.profile = read_profile()
        temporary = tempfile.TemporaryDirectory(prefix="cycles-p07-")
        self.addCleanup(temporary.cleanup)
        self.base = temporary.name
        self.device = str(uuid.uuid4())

    def store(self):
        """A new object each time, as after an application restart."""
        return DriveStore(self.device, state_base=self.base)

    def tap(self, session, key):
        session.press(key)
        session.advance(100)
        session.release(key)
        session.advance(300)

    def walk(self, session, *actions):
        """Press keys or turn LEVEL/DATA by one. Return each settled screen."""
        seen = []
        for action in actions:
            if action == "+1":
                session.turn(4, 1)
            else:
                self.tap(session, action)
            session.advance(900)
            session.advance(600)
            seen.append(session.lcd().lit())
        return seen

    def slot(self, session):
        return self.walk(session, "SETTINGS", "+1", "PITCH", "+1", "PITCH")

    def cleared_steps(self, session):
        """Steps of the active pattern that stay dark in grid recording."""
        self.tap(session, "RECORD")
        lit = set()
        for _ in range(20):
            session.advance(50)
            lit |= {self.profile.leds.get(led) for led in session.leds()}
        self.tap(session, "RECORD")
        self.assertIn("RECORD", lit)
        return [step for step in self.profile.trigs if step not in lit]

    def run_guest(self, operate):
        with adapter.EmulatorSession(STOCK) as session:
            self.assertTrue(session.start(storage=self.store()).mounted)
            session.advance(900)
            self.assertEqual(self.cleared_steps(session), [], "factory pattern at boot")
            operate(session)
        self.assertIs(session.state, adapter.State.STOPPED, session.error)
        report = session.stop()
        self.assertTrue(report.graceful)
        self.assertTrue(report.workspace_removed)
        self.assertTrue(report.storage_committed)
        self.assertTrue(report.source_unchanged and report.copy_unchanged)

    def expect_empty(self, session):
        self.assertEqual(self.slot(session), EMPTY)

    def edit_and_save(self, session):
        self.tap(session, "RECORD")
        for step in EDITED:
            self.tap(session, step)
        self.tap(session, "RECORD")
        self.assertEqual(self.cleared_steps(session), EDITED)
        self.expect_empty(session)
        self.assertEqual(self.walk(session, "+1", "PITCH", "PITCH", "PITCH"), SAVING)

    def load_saved(self, session):
        self.assertEqual(self.slot(session), SAVED)
        self.assertEqual(self.walk(session, "PITCH"), LOADED)
        self.walk(session, "BACK", "BACK", "BACK")
        self.assertEqual(self.cleared_steps(session), EDITED)

    def crash(self):
        with adapter.EmulatorSession(STOCK) as session:
            session.start(storage=self.store())
            session.advance(900)
            self.assertEqual(self.slot(session), SAVED)
            self.walk(session, "+1", "+1", "PITCH")  # leave unsaved work in the guest
            session._proc.kill()
            session._proc.wait()
            with self.assertRaises(errors.WorkerDied):
                session.advance(100)
        self.assertIs(session.stop().storage_committed, False)

    def test_saved_project_and_pattern_survive_restart_restore_reset_and_rollback(self):
        self.run_guest(self.expect_empty)
        baseline = self.store().snapshot("Baseline")
        self.run_guest(self.edit_and_save)
        self.run_guest(self.load_saved)

        committed = self.store().status()
        self.crash()
        self.assertEqual(self.store().status(), committed)

        saved = self.store().restore(baseline)
        self.run_guest(self.expect_empty)

        self.store().restore(saved)
        rollback = self.store().reset()
        self.assertIsNone(self.store().status()["active"])
        self.run_guest(self.expect_empty)

        self.store().restore(rollback)
        self.run_guest(self.load_saved)
        report = self.store().check()
        self.assertTrue(report["ok"], report)
