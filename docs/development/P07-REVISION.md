# P07 revision report

17 December 2026. **[Independent review complete](P07-REVIEW.md#final-independent-review).** This
answers the [independent review](P07-REVİEW.md), which was not changed. The
[second review](P07-RE-REVIEW.md) closed these findings as R1 to R3 and left R4
open, which the [second revision](#second-revision--r4) below fixes. See the
[guide](P07.md) for behavior and limits. P08 was not started.

## Result

All three findings are correct. Each was reproduced by a permanent test on the
old code before the fix, and each test passes now.

| # | Finding | Reproduced on the old code | Now |
| --- | --- | --- | --- |
| 1 | High. Reset near the index limit cannot be undone | 5,273 manual snapshots, 285 bytes left. `reset` passed, `restore(rollback)` hit the limit | The number of snapshots no longer limits undo |
| 2 | High. A read error makes a sound image unreachable | EIO, then ENOSPC. The image was left under a `.damaged-*` name only | A read error stops the save and the image keeps its name |
| 3 | Medium. A large version 1 index fails at the end of a session | 6,000 entries saved, 6,500 and 9,000 failed | All three sizes are saved with every entry in order |

## Finding 1 · Undo at the index limit

**Cause.** Reset and restore each add a snapshot of the state they replace. All
snapshots shared one file with a 1 MiB limit and nothing could leave it, so any
reset could be the last change the store accepted.

**Fix.** The history can now grow. When the index would exceed its limit,
entries that are already committed move to archives. An archive is a read-only
file named by its SHA-256, and it names the archive before it. `index.json` names
only the newest one, so its size does not depend on the length of the history.

The order of a commit is: write, flush and rename the archives, flush the folder,
then replace `index.json`. Until that last step the new archives are unused files,
and a reader without the lock sees the old or the new state. A new entry stays in
the index, so a repeated attempt writes the same archives and leaves no extras.

**Rejected.** Reserved space or a higher limit only moves the point of failure,
because Studio has no command that removes snapshots. Refusing the reset would
leave the user at the limit for good. Skipping the rollback entry for a state that
already has a snapshot still fails when a session saves new content in between.

## Finding 2 · Read errors taken for damage

**Cause.** There were two faults. `_verify` turned every `OSError` into
"damaged". `publish` then renamed the stored file away before the new copy had
its name, so a second error or a kill left the index pointing at nothing.

**Fix.**

* Only a missing file, a link in its place, a wrong type or mode, or a wrong
  SHA-256 count as a problem of the image. Any other read error, or a file that
  changes while it is read, stops the save. Nothing is renamed.
* For a proven damaged file, the new copy is finished first. The damaged file then
  gets a second name by hard link, and one rename puts the good copy in place. The
  name in the index exists at every moment. If the rename fails, the second name is
  removed.
* Integrity checks and the Explorer report "unreadable" apart from "damaged".

Reset and restore still work when the active image is unreadable, because a bad
sector must not block recovery. The rollback entry is marked as unverified. It can
be restored once the image can be read again.

## Finding 3 · Version 1 stores

**Cause.** A converted entry is larger than the original, and the size was first
checked when the session was saved. The adapter then removes the workspace.

**Fix.** The archives of finding 1 also hold converted entries, so a valid version
1 store of any size can be saved. Conversion still waits for the next change, and
reading changes nothing. In addition, `stage` now checks before the worker starts:

* it encodes the index that a save would write, and
* it allocates and releases a temporary file with the size of that index, its new
  archives and the active image. A full disk, a quota or a folder without write
  access therefore refuses the launch.

## Files

* `src/cycles_studio/storage.py`: archives, error classes, safe replacement, room
  check.
* `src/cycles_studio/drive_image.py`: a separate error for a file that changes
  while it is read.
* `src/cycles_studio/storage_explorer.py`, `desktop.py`: wording and the
  "unreadable" state.
* `tests/unit/test_storage.py`: 13 new tests.
  `tests/integration/test_storage_explorer.py`: 1 new test. No existing test line
  was changed or removed.
* P07, P07-REVIEW (a pointer to this report), ROADMAP, ARCHITECTURE, SECURITY,
  CHANGELOG, EMULATION_LIMITATIONS, JOURNAL and this report.

The adapter, the worker and all confinement code are unchanged.

## Evidence before and after

The final test files were run against a copy of the old sources.

| Tests | Old code | New code |
| --- | --- | --- |
| Finding 1: undo after reset, and six undos in a row | 2 of 2 fail | Pass |
| Finding 2: read errors at open and while hashing, reported state, failed and killed replacement | 5 of 5 fail | Pass |
| Finding 3: 6,000, 6,500 and 9,000 entries, refused save, no worker started | 3 of 3 fail | Pass |
| Archives: damage, write errors at 12 steps, kill at each rename | 3 of 3 fail, as archives did not exist | Pass |
| Explorer shows "unreadable" | 1 of 1 fails | Pass |

The first versions of the tests had two faults of their own. Failed comparisons
of large files stalled on printing the difference, and one test expected more
write steps than a commit has. Both were corrected before the final runs.

## Results

| Check | Passed | Failed | Skipped |
| --- | --- | --- | --- |
| `tests.unit.test_storage` | 40 | 0 | 0 |
| Storage Explorer, Firmware Manager and stock storage files, no firmware | 33 | 0 | 3 |
| Discovery, frontend Python 3.12 | 193 | 0 | 25 |
| Discovery, host Python 3.14 | 145 | 0 | 73 |
| Ruff lint and format, 48 Python files | Pass | 0 | — |
| Worktree guard, 94 files | Pass | 0 | — |
| Git index guard | — | — | Not run, `.git` is empty |
| Stock storage test, OS 1.13, seven boots | 1 | 0 | 0 |
| `StockStorageExplorer`, OS 1.13 | 1 | 0 | 0 |

`ruff format --check .` also flags a Python example in `P03.md`. It did so before
this revision and was left alone.

The skipped tests need stock firmware or another environment and do not count as
passed. The two stock storage tests were then run on their own with the final
sources and took 724 s and 86 s. They used temporary state. The source ZIP kept
its SHA-256, size, modification time and mode. The owner's state folder does not
exist and was not created. The stock tests do not reach the index limit or inject
errors. Only synthetic images cover those cases. The other stock tests were not
repeated, because the worker and adapter did not change.

One-time checks on temporary stores: the first P07 code opened, checked and reset
a small store written by this version. It refused a version 3 store and left every
file unchanged. A reader without the lock saw only complete states while archives
were written.

## Compatibility

| Store | This version | First P07 version |
| --- | --- | --- |
| Version 1 | Opens unchanged. The next change converts it | Same, but fails when large |
| Version 2 | Opens. Stays version 2 while it fits one file | Opens |
| Version 3, written only when archives are needed | Opens | Refused, nothing is changed |

No image, snapshot or ID is changed by the conversion. There is no way back from
version 3 to version 2. `check` and `status` can return the new state
`unreadable`.

## Remaining risks

* Undo and saving still need disk space and a working disk. The room check
  reserves nothing. A disk that fills up later, or a much larger card, still loses
  that session's changes. The first launch has no image size to check against.
* If a session ends with the exact content of an earlier, inactive image that
  cannot be read at that moment, the save stops and that session is lost. The last
  saved state stays active. This follows the review's request to stop.
* A large store depends on several index files. One damaged archive blocks the
  whole store, like a damaged index. Nothing repairs it. The images remain.
* A kill between the hard link and the rename leaves a damaged file with two
  names. It stays damaged until the same content is saved again or another
  snapshot is restored.
* A file system without hard links cannot replace a damaged image. The save fails
  and changes nothing.
* Kills were tested, power loss and failing disks were not. Images and archives
  are never cleaned up.

## For the re-review

1. `_encode` and `_write_index`: the commit order, and which entries move.
2. `_read_archives` and `load`: whether every missing or wrong archive is refused.
3. `_read_card`, `_examine` and `_verify`: which errors count as damage.
4. `publish` and `_kept_aside`: the replacement and its cleanup.
5. `_require_room`: whether a refused launch is right when there is no room.
6. The choice to let reset and restore proceed with an unreadable active image.

## Second revision · R4

**Finding confirmed.** If an archive was lost or altered after the lease had opened
a version 3 store, `publish` returned without an error, also for unchanged content.
The adapter reported the +Drive as saved, and the next opening refused the store.

**Cause.** Archives were verified only when the lease opened the store. Before a
commit, `_unchanged` read `index.json` again but not the archives that it names.

**Fix.** `_confirm` in `storage.py` replaces `_unchanged`. It reads the stored
index again and verifies every archive from the newest to the oldest: file type,
owner, SHA-256, form and link. It runs at two places:

* right before a new index replaces the old one, starting from the archive that the
  new index names. This includes archives written by the same commit, and it covers
  sessions, snapshots, restore and reset.
* before an unchanged save returns.

A missing or altered archive gives the `StorageError` for a damaged index. A read
error gives its own message. `index.json` is not touched in either case. The
adapter needed no change: it already reports a `StorageError` as not saved.

| Acceptance criterion | Evidence in `tests.unit.test_storage` |
| --- | --- |
| Every link is verified before activation and for unchanged content | `test_archive_broken_during_a_session_refuses_the_save`: each of four archives, missing and altered with the same size, with the same and with new content |
| `StorageError`, index bytes kept | Same test, and `test_archive_broken_during_a_lease_refuses_every_change` for snapshot, restore and reset |
| The adapter reports no save | `test_adapter_reports_no_save_when_an_archive_broke`. The real `start` and `stop` run with a synthetic worker, and once without damage as a control |
| State and history return in order after the damage is undone | First test. The next save then succeeds |
| New links as well | `test_new_archive_lost_before_its_index_is_active_refuses_the_save` |
| Read errors are not called damage | `test_unreadable_archive_refuses_the_save_without_calling_it_damaged` |

All five tests fail on the previous sources and pass now. The fixture for the long
chain first expected three archives but builds four, and was corrected. No
existing test was changed.

| Check | Passed | Failed | Skipped |
| --- | --- | --- | --- |
| `tests.unit.test_storage` | 45 | 0 | 0 |
| Storage Explorer, Firmware Manager and stock storage files, no firmware | 33 | 0 | 3 |
| Discovery, frontend Python 3.12 | 198 | 0 | 25 |
| Discovery, host Python 3.14 | 150 | 0 | 73 |
| Ruff lint and format, worktree guard with 95 files | Pass | 0 | — |
| Git index guard | — | — | Not run, `.git` is empty |
| Stock storage test, OS 1.13, seven boots, 702 s | 1 | 0 | 0 |
| `StockStorageExplorer`, OS 1.13, 85 s | 1 | 0 | 0 |

The stock tests ran with the final sources on temporary state, and the source ZIP
was unchanged. They use small stores without archives, so R4 itself is covered only
by synthetic images.

**Files.** `storage.py`, `test_storage.py`, ROADMAP, P07, CHANGELOG, JOURNAL and
this report. The store format did not change.

**Remaining limits.**

* Damage in the moment between the check and the rename, or after the save, is
  found at the next opening.
* A refused save loses that session's changes for the user. Its image may remain
  as an unused file, but Studio has no command to activate it.
* Studio does not rebuild a broken archive, although the open lease still holds
  its entries. The review asks for a refusal. The store stays closed until the
  file is put back, for example from a backup.

**For the next review.** `_confirm` and its two callers, and whether refusing,
rather than rebuilding the archive, is the right end of such a session.
