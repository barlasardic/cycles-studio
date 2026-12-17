# P07 implementation report

17 December 2026. **[Final independent review complete](#final-independent-review).** See the
[guide](P07.md) for behavior and limits.

> This report describes the first implementation. The
> [independent review](P07-REVİEW.md) requested changes. The
> [revision report](P07-REVISION.md) replaces it where they differ.

## Existing implementation

`DriveStore` already had a private store per device UUID, an exclusive lock,
sparse copies with bounded memory, SHA-256 names, an atomically replaced index,
snapshots, restore, reset and a command line. The adapter already staged a
verified copy and committed only after a clean stop. These parts were kept.
The worker, the adapter, `drive_image.py` and all confinement code are unchanged.

## Faults found and fixed

Faults 1 to 6 were reproduced on synthetic images before the change.

| # | Fault | Now |
| --- | --- | --- |
| 1 | Each commit deleted the previous image if no snapshot used it | No image is ever deleted |
| 2 | A damaged active image blocked restoring a good snapshot and resetting | Both work. The damaged image is kept and its snapshot marked |
| 3 | Damage to the old image made a finished session's commit fail, losing the work | The new card is committed. A damaged file with the same name is set aside |
| 4 | One missing image made `status` fail | Each image reports its own problem |
| 5 | A crash during the first index write locked the store for good | The store opens, because nothing had been committed |
| 6 | Viewing a device created storage for it | Viewing creates nothing and needs no lock |
| 7 | Full disk, denied access and damage gave one vague message | Each has its own message |
| 8 | If the disk did not confirm an index update, memory and disk could disagree | The new state is used and the missing confirmation is reported |
| 9 | Boot progress called persistent storage disposable, and storage errors had no text | Both are named. The end of a session says whether the +Drive was saved |
| 10 | The stock test did not save a project | Replaced, see below |

**The old firmware evidence was mislabeled.** The last key press of the P07
stock test confirmed **Load**, the menu's default, on an empty slot. The
firmware then stored a blank project named "New". This was seen on the virtual
LCD. The store did keep that change, but no saved project or pattern was ever
tested. The P02 worker uses the same sequence. Its code is unchanged and its
report now carries a correction.

## Added

* Snapshot times, names and origin in index version 2. Version 1 stores open.
* Integrity check, separate usage figures and read-only access during a session.
* The Storage Explorer, and blocking between sessions and storage changes.
* `check` and `snapshot --name` on the command line. The `status` output has
  new fields, and each snapshot is now an object.

## Files

Created: `src/cycles_studio/storage_explorer.py`,
`tests/integration/test_storage_explorer.py`, `docs/development/P07.md` and
this report. Modified: `storage.py`, `desktop.py` and one message in
`firmware_manager.py` under `src/cycles_studio`, `tests/unit/test_storage.py`,
`tests/integration/test_storage.py`, README, ROADMAP, ARCHITECTURE, SECURITY,
CHANGELOG, JOURNAL, P02, P06 and EMULATION_LIMITATIONS.

## Results

| Check | Passed | Failed | Skipped |
| --- | --- | --- | --- |
| Ruff lint and format, 48 files | Pass | 0 | — |
| Worktree guard, 92 files | Pass | 0 | — |
| Discovery, host Python | 132 | 0 | 72 |
| Discovery, frontend Python | 179 | 0 | 25 |
| `tests.unit.test_storage` | 27 | 0 | 0 |
| `tests.integration.test_storage_explorer`, synthetic | 19 | 0 | 1 |
| Storage, Explorer and manager tests under full CPU load, 2 runs | 58 each | 0 | 2 each |
| Stock storage test, OS 1.13 | 2 runs | 0 | 0 |
| Stock session through the desktop and Explorer, OS 1.13 | 2 runs | 0 | 0 |

The first versions of three tests failed because of their own fixtures: a
reused file name, content that was already stored, and a click before the boot
button was enabled. They were corrected without weakening an assertion.
The load runs preceded one last change, which moves a device ID check off the
GUI thread and adds a test.

The stock run covers seven boots: blank, save, restart and load, killed
worker, restored baseline, reset, and rollback. The [guide](P07.md#firmware-evidence)
lists them. The source ZIP kept its SHA-256, size, modification time and mode.
All runs used temporary state. The owner's state folder does not exist and was
not created.

**Not run:** the Git index guard, because `.git` is empty. The P02, P04, P05
and P06 stock tests, because the worker and adapter did not change.

## Open risks

* A failure while saving at the end of a session loses that session's changes.
* Images accumulate, and there is no cleanup command.
* A damaged index is refused, not repaired.
* Power loss and failing disks were not tested.
* The stock test identifies menus by pixel counts of OS 1.13.
* Browsing guest files is unavailable.

## Final independent review

17 December 2026. **P07 complete.** The [second review](P07-RE-REVIEW.md)
closed R1–R3. Independent checks of the [R4 revision](P07-REVISION.md#second-revision--r4)
close the remaining finding.

Before replacing the index, [the writer](../../src/cycles_studio/storage.py#L578)
checks the entire proposed archive chain, including newly written links.
[Unchanged saves](../../src/cycles_studio/storage.py#L649) check the current
chain too. Refusing a broken chain preserves the old index and leaves recovery
to an explicit repair.

I repeated the original failures in private temporary stores. After staging B,
I altered the oldest of two archives without changing its length, mode or mtime.
In a separate store I moved the newest of five archives out of place. Each
store refused both B and C with StorageError and kept index.json byte-for-byte
unchanged. Restoring the archives brought back B and all 6,500 and 12,463
snapshot IDs respectively in order. Both stores then accepted C and passed
integrity checks.

The storage unit, Storage Explorer, Firmware Manager and storage integration
suites ran with Python 3.12.14 and Qt offscreen. 78 passed and 3 were skipped.
The adapter regression uses a synthetic worker and verifies that a refused
save reports storage_committed=False. Stock tests were not repeated here.
The revision report records those runs on small stores without archives.
Ruff lint and format passed for storage.py and test_storage.py. The worktree
guard passed. Git metadata was unavailable for the index guard.

Damage after verification can still surface on the next open. A refused save
does not activate the session's changes. The application does not reconstruct
a broken archive. Guest file browsing remains unavailable.
