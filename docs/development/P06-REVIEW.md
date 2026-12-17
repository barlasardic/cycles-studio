# P05.2 and P06 · Consolidated revision report

17 December 2026 · Ubuntu x86-64 · Python 3.12.14 (frontend) and 3.14.4
(host) · Qt offscreen · Ruff 0.16.10. Codex reported the findings. Claude
Code reproduced and fixed them.

**Later outcome:** P06 passed independent Codex review, as reported by the owner.
The P05.2 revision is still pending. The text below was written before that.

**Both milestones are pending independent Codex review.** The author of these
fixes also wrote their tests, so this report is not an acceptance.

## Repository state

`.git` is an empty directory in this checkout, so there was no commit, diff or
index to inspect. A copy of the tree was taken outside the project first, and
every change below was compared with it. Partial work from P07 to P10 and P13
was left in place. Nothing was committed, pushed or published.

All reported findings were still present. Firmware-free discovery passed 127
tests before any change.

## Findings and corrections

The three P05.2 findings and four related audio faults are in the
[P05.2 review](P05.2-REVIEW.md#consolidated-revision).

| ID | Reproduced on the old code | Root cause | Correction |
| --- | --- | --- | --- |
| P06-01 | The form showed `b.syx`, Boot was enabled, and `a.syx` was launched | Boot used the saved device and ignored the form | Boot is disabled in the same event as an edit, with an explanation and **Discard Changes**. The launch carries the package ID the user was shown, and is refused if the selection or saved device changed during validation |
| P06-02 | "The package changed" appeared next to "Stock identity: Model:Cycles OS 1.13" | A failed recheck changed only the status line | Every check gives one explicit state, stored per package. The report separates the current file from the catalog record |
| P06-03 | Both direct commands failed with `ModuleNotFoundError` | These two files did not add `src` to the path, and one used a name that exists only during discovery | They use the same import convention as the other tests |
| P06-04 | The roadmap said Planned | The documents were not updated with the code | The project documents were synchronized |

The focused audit confirmed and fixed five more faults in the same code.

| Fault | Effect | Correction |
| --- | --- | --- |
| Adding or removing a package reloaded the device form | Unsaved edits vanished without notice | Edits survive every reload except their own save |
| A file swapped between the fingerprint and the stock gate | The stock hash was stored as unverified | A rejected file is read again, and changed bytes are reported as Modified |
| A damaged LZMA entry raised an unhandled error in the gate | The package could not be cataloged as unverified and gave a generic error | Every parse error of the gate means unverified |
| A crash during a catalog write left a journal that a read-only connection cannot roll back | The catalog could not be read until the next write | Readers open with `mode=rw`, which never creates a file |
| A device whose package was not in the list showed another package | The form named a package the device did not use | The list shows no selection |

The stock gate, the adapter's hash binding, worker confinement, the endpoint
checks, the pinned emulator, the clock and the sample rate are unchanged.

## Files

* Audio: `audio.py`, `audio_lab.py`, `audio_pacing.py`, `audio_playback.py`
* Firmware: `firmware.py`, `firmware_manager.py`
* Formatting only: `debugger.py`, `worker.py`. Their syntax trees are identical
  before and after
* Tests: `test_audio.py`, `test_speaker.py` (unit and integration),
  `test_firmware.py`, `test_firmware_manager.py`
* Created: this report
* Documents: README, ROADMAP, ARCHITECTURE, CHANGELOG, SECURITY, the journal,
  the limitations, P05.2, its review and P06

## Regression tests

33 tests were added and none were removed. Existing speaker tests now click
the separate Stop button, and one checks exact counter values in addition.

| File | Added | Covers |
| --- | --- | --- |
| `unit/test_audio.py` | 5 | Second and first write failures, backpressure, overflow, silence, monitor cleanup |
| `unit/test_speaker.py` | 8 | Partial batch, buffering failure, start and stop requests, cancellation, restart |
| `integration/test_speaker.py` | 4 | Stale Stop, rapid clicks, stop and close during a start, zero-frame failures |
| `unit/test_firmware.py` | 7 | File states, comparison, swapped file, damaged ZIP, interrupted and concurrent writes, shown package |
| `integration/test_firmware_manager.py` | 9 | Unsaved changes, device switching, unlisted package, +Drive UUID, changes and shutdown during validation, late results |

Run against the old sources, 28 of the new tests fail. For P052-01, P052-03
and parts of P052-02, P06-01 and P06-02 they can fail only because the new
buttons, attributes or return values do not exist there. A separate script
that used the old interface gave the behavior listed in the "Reproduced"
columns. Five tests pass on both versions and guard existing behavior: a
failure while buffering, concurrent catalog writes, device switching, the
+Drive UUID, and closing Studio during validation.

One new test failed once in four repeated runs. It ended a session before the
session thread had started it. The test now waits for the ready state. It then
passed eight repeats, and the whole focused set passed three more, plus three
with every CPU core loaded.

## Results

| Check | Before | After |
| --- | --- | --- |
| Ruff lint | Pass | Pass |
| Ruff format | 2 files flagged | Pass, 46 files |
| Worktree guard | 87 files, 0 rejected | 88 files, 0 rejected |
| Discovery, host Python | 127 run, 36 skipped, 0 failed | 160 run, 49 skipped, 0 failed |
| Discovery, frontend Python | 127 run, 24 skipped, 0 failed | 160 run, 24 skipped, 0 failed |
| Focused audio | Not run separately | 40 run, 0 skipped, 0 failed |
| `tests.unit.test_firmware` | Import error | 13 run, 0 skipped, 0 failed |
| `tests.integration.test_firmware_manager` | Import error | 11 run, 1 skipped, 0 failed |
| Isolated stock speaker, two runs | Not run | 2 passed |
| Isolated managed stock boot | Not run | 1 passed |

The host interpreter has no Qt, so it skips the desktop tests. The other skips
need local firmware or the pinned runtime, which runs its own tests in a
separate process. A copy of the tree without `.cycles` also passed discovery
with both interpreters, with 63 skips each.

Both speaker runs delivered 240,000 guest frames in 5.00 s with no gaps,
underruns or drops. The P05.1 benchmark was not repeated, because the emulator,
worker behavior and pacing schedule did not change.

The original ZIP had the same SHA-256
(`bea11b4e3e996a92c0651d1d1039542e41df183da876208bed1cf4c4e9b7f6b2`), size,
modification time and mode before and after the stock runs. No player process
or Studio temporary directory remained.

## Commands

Run from the project root without `PYTHONPATH`.

```sh
ruff check src scripts tests benchmarks
ruff format --check src scripts tests benchmarks
python3 -B scripts/guard.py --worktree
env -u CYCLES_STOCK -u CYCLES_P06_STOCK python3 -B -m unittest discover -s tests -v
export QT_QPA_PLATFORM=offscreen
env -u CYCLES_STOCK -u CYCLES_P06_STOCK \
  .cycles/frontend/bin/python -B -m unittest discover -s tests -v
.cycles/frontend/bin/python -B -m unittest -v tests.unit.test_audio \
  tests.unit.test_speaker tests.integration.test_speaker.DesktopSpeaker
.cycles/frontend/bin/python -B -m unittest -v tests.unit.test_firmware
.cycles/frontend/bin/python -B -m unittest -v tests.integration.test_firmware_manager
CYCLES_SPEAKER_TEST=1 CYCLES_STOCK="$HOME/Downloads/model-cycles_OS1.13.zip" \
  .cycles/frontend/bin/python -B -m unittest -v \
  tests.integration.test_speaker.DesktopSpeakerStock
CYCLES_P06_STOCK="$HOME/Downloads/model-cycles_OS1.13.zip" \
  .cycles/frontend/bin/python -B -m unittest -v \
  tests.integration.test_firmware_manager.FirmwareManagerStock
```

## Remaining limits and risks

* No physical output was opened. Hardware clock drift, real underruns, latency
  and sound quality stay unmeasured. No run lasted longer than a few minutes.
* A check describes one moment. The adapter's hash binding, not the displayed
  state, protects against a file that changes before launch.
* A read from a stalled network drive delays closing Studio until it returns.
* Validation states and unsaved edits are not kept after Studio exits.
* Managed boot was tested with the official ZIP, not with a raw SYX. The stock
  run used disposable storage. The persistent +Drive selection was tested with
  synthetic sessions only.
* The tests ran offscreen on one Linux host.

## Outside this scope

* `.git` is empty, so the index guard `scripts/guard.py` cannot run. Only its
  worktree mode was used.
* P07 to P10 and P13 have code or journal entries while the roadmap lists them
  as Planned. Their state needs its own review.
* `debugger.py` is not opened from the desktop.
* **Open Stock OS…** reports a generic session failure for a ZIP with a damaged
  LZMA entry, because the adapter does not list that error. This was found by
  reading the code. Nothing starts.
* Boot progress says "Preparing disposable storage" for persistent sessions
  too.

## Second revision · P06-05 and P06-06

17 December 2026 · same host and tools. Codex reported two more P06 findings.
Claude Code reproduced both with new tests on the unchanged sources, then
fixed them. The sections above describe the first revision and its counts.
**P06 stays pending independent Codex review.**

| ID | Reproduced on the old code | Root cause | Correction |
| --- | --- | --- | --- |
| P06-05 | A second catalog connection moved the device from `a.syx` to `b.syx` while `a.syx` was validated. `a.syx` was launched | The catalog was read once, before validation. The window compared its selection only with its own copy | The device and its package record are read again, in one transaction, after validation. Any difference in UUID, name, package, path, hash or stock verdict stops the boot, and the form shows the saved values |
| P06-06 | `a.syx` was changed and added again. Its older record still showed Verified | A result was stored only under the record that was checked | One reading of a path now updates every record of that path. A record with another hash becomes Modified |

The second correction also covers rechecks, managed boots and failed attempts
to add a file, because each of them reads the same path. Catalog records are
not changed by any of this. The stock gate, the SHA-256 recheck and the
adapter's hash binding are unchanged. A boot stopped by a catalog change adds
no history entry, because the package itself passed.

Changed files: `firmware.py`, `firmware_manager.py`, `test_firmware.py`,
`test_firmware_manager.py`, this report, P06, the journal and the changelog.

Four tests were added. All four fail on the old sources. They hold validation
open or change the catalog from inside it, so they do not depend on timing.

| Check | Result |
| --- | --- |
| Ruff lint and format | Pass, 46 files |
| Worktree guard | 88 files, 0 rejected |
| Discovery, host Python | 164 run, 52 skipped, 0 failed |
| Discovery, frontend Python | 164 run, 24 skipped, 0 failed |
| `tests.unit.test_firmware` | 14 run, 0 skipped, 0 failed |
| `tests.integration.test_firmware_manager` | 14 run, 1 skipped, 0 failed |
| Both firmware modules repeated | 2 more passes, and 2 with every CPU core loaded |
| Isolated managed stock boot | 1 passed |

The commands are those listed above. The original ZIP kept its SHA-256, size,
modification time and mode. The stock speaker test was not repeated, because
no audio code changed. The index guard still cannot run without a Git
repository.

Remaining limits:

* A short gap remains between the second catalog read and the launch. A
  change saved in that gap applies to the next boot. The launched bytes are
  still bound to the validated hash, and the +Drive to the device UUID.
* Validation states belong to one window. If another Studio process adds a
  changed file, this window shows its earlier, timed result until it reads
  the path itself.
* Records are grouped by their exact saved path. The same file reached
  through another path is a separate entry.
