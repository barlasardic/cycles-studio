# P08 · Implementation report

17 December 2026. **[Independent review requested changes](P08-CODEX-REVIEW.md).** This is the
implementer's report, not an independent review. The [guide](P08.md) describes use.
The [revision report](P08-REVISION.md) of 18 December covers those changes and has the
current test results.

## What existed

The protocol, adapter and worker already had `debug_registers` and
`debug_memory`, with limits, the opt-in and the refusal of a persistent +Drive.
`debugger.py` was a minimal window for one session, started from the command line.
None of it had a test. **`protocol.py`, `adapter.py`, `worker.py` and `panel.py` are
byte-identical to their state before P08.** Only tests were added for them.

## What changed

| File | Change |
| --- | --- |
| `src/cycles_studio/debugger.py` | Rewritten window and session thread: start, run, pause, advance, end, change marks, SR decoding, stack, hexadecimal and ASCII memory |
| `src/cycles_studio/desktop.py` | **Debugger** button. Closing the instrument ends the debugger's session first |
| `tests/unit/test_adapter.py` | 5 tests: request limits, reply checks, opt-in, only two debug operations exist |
| `tests/integration/test_worker.py` | 6 tests on the pinned engine with synthetic memory and code |
| `tests/integration/test_session.py` | 1 test: a real confined probe worker refuses debugging |
| `tests/integration/test_debugger.py` | 13 offscreen window tests with a fake session, 4 opt-in stock tests |

## Decisions

* **A separate session.** The debugger needs the baseline mode and a disposable
  +Drive. Sharing the instrument's session would have put the opt-in there.
* **20 ms slices.** Pause, end and close take effect between bounded advances.
  Deadlines for single requests are 30 seconds instead of 120.
* **Readings carry their session thread.** The window drops those of another
  session and clears all values as soon as a session is ending.
* **No value leaves the window.** Labels cannot be selected, and **Read at A7**
  does not put A7 in the editable address field. Failures show an error code's
  text, never an exception message.

## Single steps and breakpoints

Neither is offered. They were measured in a scratch copy of the worker, on stock
OS 1.13 in the normal confinement. That code is not in the project. State was
compared by hashes of registers, stack, LCD and PCM at seven points.

| Measurement | Result |
| --- | --- |
| 200 direct `emu_start(count=1)` calls at a pause | PC never moved. An exhausted block budget is the likely cause, which is not confirmed |
| A code hook on one busy address for 5 ms | 34,635 hits and the same state as without the hook |
| `emu_stop` from that hook | The engine step ended exactly at the address. The run loop then went on and completed the 5 ms. The state matched the run without a stop |

A breakpoint therefore looks possible. It needs a run loop that stays paused in
the middle of a timer step, and proof that timers and interrupts then continue
correctly. One address and one schedule do not show that. A step also needs its
own block budget and timer service. Both would change the worker, so they are
left for a separate decision. My first explanation, that any stop changes the
guest, was wrong and was removed from the window.

## Results

| Check | Result |
| --- | --- |
| All tests, Python 3.12.14 with Qt offscreen | 252 run, 0 failed, 35 skipped |
| All tests, host Python 3.14.4 without Qt | 252 run, 0 failed, 96 skipped |
| Before P08 | 223 run, 25 and 73 skipped |
| Ruff lint and format | Passed, 49 files |
| Worktree guard | 98 files, 0 rejected |
| Git index guard | **Not run.** `.git` is empty |

The worker tests are skipped in the Qt run and repeated by `RuntimeRun` under the
P01 runtime. Firmware tests are skipped without their opt-in.

### Synthetic evidence

The worker tests use the patched engine without firmware. Reading SR between a
compare and its branch did not change the branch. Reads and refusals left
registers, page mappings and memory unchanged. The window tests use invented
values and cover a crash, a deadline, a protocol error, a guest halt, cancel and
close during boot, a blocked worker, and late results of an old session.

### Stock OS 1.13

These ran in the confined worker and report only assertion results. Eight tests
passed in 392 seconds: the four below, `DesktopStock` and three `StockSession`
tests.

* Two sessions with the same schedule of keys and advances had equal registers,
  64 stack bytes, LCD, PCM and status at four points. One was inspected at 16
  pauses, with a probe of all 128 DDR pages twice each time. Refused pages stayed
  unmapped.
* A worker without the opt-in refused both reads although the parent asked.
* The window booted, read the stack, ran, paused, advanced and ended cleanly. In
  a second session the worker was killed during a run. The window reported it and
  kept no value.
* A stopped (SIGSTOP) worker hit the deadline, shortened to 3 seconds for the
  test. Closing the window cancelled a boot.

The source ZIP kept its SHA-256, size, modification time and mode. No workspace
remained, and no state folder was created.

## Not verified

* A guest halt on real firmware. Only a scripted halt was tested.
* Use on a real display, with a screen reader, or started as a module.
* The P02, P05, P06 and P07 stock tests were not repeated. The code they use did
  not change, apart from the new button and close order in `desktop.py`.

## Known limits

* The pinned engine **aborts the process** if SR is read before it was ever set.
  The worker refuses debug reads until a boot has restored a checkpoint, which
  sets it. Recheck this before changing the engine.
* The length of advances changes the guest's timeline, also without inspection.
* The change marks compare with the last reading shown, about 0.25 seconds apart
  during a run.

## For the Codex review

1. Can any request order reach `op_debug_registers` before a checkpoint restore?
2. Is dropping readings by session thread complete, including during teardown?
3. Is the close order in `Instrument.closeEvent` right when both sessions run?
4. Is the comparison in `DebuggerStock.play` strong enough to show neutral reads?
5. Can a guest value reach a log, the clipboard or an exception message?
6. Is leaving out steps and breakpoints justified by the measurements?
