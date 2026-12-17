# P08 · Revision report

18 December 2026. **Complete, [independently verified](P08-RE-REVIEW.md).** This is the
implementer's answer to the [independent review](P08-CODEX-REVIEW.md), which is
unchanged. The [guide](P08.md) describes the debugger.

## R1 · Worker death at rest

**Cause.** `DebugSession.run` waited for the next command without a limit. A dead
worker was noticed only by the next request.

**Change.** The thread that owns the session now wakes every 0.25 seconds while it
has no command and calls the new `EmulatorSession.check_worker()`. That looks only
at the process and sends the worker nothing, so emulated time and the guest stay
as they are. If the process has ended, it takes the same path as a failed request:
the adapter cleans up once, records `WorkerDied`, and the window shows the error,
clears every value and allows a new start. This covers paused and halted guests.

End Session and closing run on the same thread as the check, so cleanup cannot run
twice. A worker that **hangs** without ending still answers nothing and is noticed
only at the next command or End Session. Asking it regularly would send requests
during a pause, so this stays a documented limit.

## R2 · Registers that change while time stands

**Cause.** `_show_registers` treated an equal timestamp as proof that nothing had
run. The pinned `spin` leaves its loop before it updates the clock when PC becomes
zero.

**Change.** Only a reading with the same time **and** the same registers counts as a
repetition and keeps its marks. Any other reading updates every label and mark.
Labels, SR description, A7 and the stack then come from one reading.

## Tests that saw other sessions

The tests compared all `/tmp/cycles-p03-*` folders before and after, so any other
session on the computer could fail them. I reproduced this with a second process
that opened and closed probe sessions:

| 3 runs of the adapter and session tests beside 83 foreign sessions | Result |
| --- | --- |
| Tests before this revision | 2 failures in every run |
| Tests after | 0 failures |

`tests/own_workspaces.py` now records the folders that the test process itself
creates and checks only those. A test shows that a foreign folder is ignored and an
own leak is still found. In `DebuggerStock` the check also moved behind the closing
of the window. Before, it ran first, so one failure could cause a second.

This fits the two failures in the review's first stock run, whose details were not
kept. That they had this cause is likely, not proven.

## Regression tests

| Test | Before the fix |
| --- | --- |
| `test_worker_death_at_rest_needs_no_command`: paused and halted, no requests in a quiet pause, restart | Failed in both |
| `test_real_process_death_at_rest`: a real confined worker and folder, synthetic guest values | Failed |
| `test_death_meets_end_session_and_close`: death during cleanup, after End Session and before closing, one removal each | Failed |
| `test_idle_worker_death_needs_no_request`: the adapter check | Failed, no such method |
| `test_registers_that_change_while_time_stands`: D7, A7, PC, SR, stack start, second reading, Read at A7 | Failed |
| `test_halt_can_change_registers_without_time`: the R2 premise on the pinned engine, synthetic code | Passed, it shows the engine's behavior |
| `test_own_workspaces_ignore_other_sessions` | New helper |
| `DebuggerStock.test_worker_death_at_rest`: OS 1.13, untouched window, restart, then death with End Session | Not run on the old code |

The `end first` and `close first` parts of the third test failed on the old code
only because the first part had left its folder behind.

## Results

| Check | Result |
| --- | --- |
| All tests, Python 3.12.14 with Qt offscreen | 260 run, 0 failed, 37 skipped |
| All tests, host Python 3.14.4 without Qt | 260 run, 0 failed, 102 skipped |
| `test_worker.py` under the P01 runtime | 22 run, 0 failed, 1 skipped (its own launcher) |
| Stock OS 1.13, alone: `DebuggerStock`, `DesktopStock`, `StockSession` | 9 passed, 470 s |
| Stock OS 1.13, two `DebuggerStock` runs at the same time | 5 passed in each, 372 s and 370 s |
| Ruff lint and format | Passed, 50 files |
| Worktree guard | 101 files, 0 rejected |
| Git index guard | Ran, but nothing is staged and no commit exists: 0 files checked, exit 1. No evidence |

Before this revision it was 252 tests. Skipped tests need the P01 runtime, Qt or an
explicit firmware opt-in. The stock source kept its SHA-256, size, modification time
and mode. No `/tmp/cycles-*` folder remained.

## Not verified

* A halt of real firmware. The halt cases use synthetic code or a scripted session.
* Use on a real display.
* The P02, P05, P06 and P07 stock tests were not repeated. The adapter gained one
  method that only the debugger calls. The worker and protocol are unchanged.

## For the re-review

1. Is the 0.25 second check acceptable, and is the hung-worker limit?
2. Does any path still show values after the session thread saw a failure?
3. Can two different readings with equal time and registers differ in the stack in
   a way that matters? The stack is always redrawn, only the marks are kept.
