# Independent review of P03

13 December 2026 · Cycles Studio · Linux x86-64

**Changes requested.** The stock adapter boots and produces genuine LCD and
audio data. Keep P03 open until the lifecycle and queue issues below are
fixed and rechecked. No implementation or test files were edited in this review.

## Fixes for Claude Code

Read AGENTS.md and ROADMAP.md first. Keep the existing confinement and stock
hash gate, append risks and acceptance checks to the journal, and limit the
patch to P03 and its tests. No physical devices, live transports, custom
images, GUI, publishing or commits. Use project source only. Leave private
firmware execution and the independent verdict to Codex.

### 1. Bound outstanding panel work across advances · high

In `src/cycles_studio/worker.py:241–247,272–282`, any advance resets the
32-command counter. This limits a single batch. It places no limit on the
total work waiting in the emulated panel. A client can alternate 32 inputs
and a 1 ms advance indefinitely. This can build a growing delay and memory
use while status reports zero pending inputs.

The pinned `emu/modelboard.py:114–139,159–188` keeps per-key and per-pad lists
and outstanding encoder transitions. A key can apply one change every four
panel frames and a pad one every forty. I queued 16 PAGE press/release pairs
on the actual upstream ModelPanel and advanced ten full panel scans.
**29 of the 32 changes were still pending.** This was a panel-level check.
The existing integration test at `tests/integration/test_session.py:185–192`
instead checks the reset counter after 10 ms of guest time.

Require a bound that follows outstanding work across calls, including
encoder turns. Ensure a held control can still be released when the queue
is full. Test repeated short advances, honest status, limit recovery and a
release under load. Preserve the existing single-command limits.

### 2. Keep malformed events in the typed failure path · high

`src/cycles_studio/protocol.py:306–307,391–397` uses the event name as a
dictionary key before checking its type. Calling check_event with a list
as the event name raised TypeError. A progress event with an integer of
10 to the power 400 for overall raised OverflowError in math.isfinite.
Both fit in a small JSON frame. These are direct validator reproductions.
I did not observe the stock worker sending either value.

The adapter translates protocol Violation into ProtocolError at
`adapter.py:421–435`. Unexpected Python exceptions can bypass the normal
failure and cleanup path during a command. Validate types and numeric bounds
before operations that can raise. Add regression cases for both examples
and confirm malformed replies consistently fail closed with typed errors.

### 3. Preserve worker death when stop is the first observer · medium

`src/cycles_studio/adapter.py:236–250,444–456` skips the stop request if the
worker has already exited, then promotes STOPPING to STOPPED. I started a
confined probe, killed that worker, waited for its exit and called stop
directly. The returned report had exit code -9, graceful false and workspace
removed true. The session reported STOPPED with no error. Calling status
first already produces WorkerDied, so the result depends on the next API call.

Record the unexpected exit as FAILED with WorkerDied and the exit code.
Keep the stop report idempotent and preserve cleanup. Test both call orders
and a death that races with shutdown.

### 4. Close parent pipe descriptors on fallback cleanup · medium

`src/cycles_studio/adapter.py:149–155,333–358,457–458` closes both parent
pipe descriptors on normal teardown. The weak reference finalizer only
reaps the process and removes the workspace. In a fresh Python process I
started a real probe, dropped the last session reference and forced garbage
collection. Its workspace disappeared but the process still had two extra
open descriptors. Repeated abandoned sessions can exhaust descriptors.

Give the normal teardown and fallback one clear owner for each descriptor.
Handle failure creating the second pipe as well. Test that repeated explicit
and fallback cleanup both restore the starting descriptor count and that
neither can close an unrelated reused descriptor.

### Additional readiness check

At `worker.py:204–215`, the loop checks for a halted guest before running
the next 100 ms. That same chunk could latch a valid LCD frame and halt.
Check the halt condition again before returning ready. This is a code-review
observation only. The local stock guest did not halt.

## Independent evidence

The project directory has no Git metadata. I compared the existing files
with the P02 source ZIP. The isolation and stock input modules matched.
The P02 worker now exposes shared confinement helpers. The P03 entry point
adds the package directory to the read rules and inherits two protocol pipes.
The firmware source ZIP retained the same SHA-256. No physical device was
used. These tests do not establish physical hardware safety.

| Check | Result |
| --- | --- |
| CPython 3.12.14 discovery without a firmware environment variable | 41 passed, 4 explicitly skipped out of 45 |
| P03 integration suite with local stock OS 1.13 | 8 passed in 69.874 s, including the 5 previously counted probes |
| P02 stock regression after shared helper refactor | Passed in 474.944 s, including paired cold boots, audio and LCD comparison, project save and rollback |
| Unique tests across separate runs | All 45 passed. The additional review findings above are outside this coverage. |
| Stock behavior | Mount, LCD, key, encoder, idle silence, stereo pad PCM, cancellation, worker death during boot, input digests and cleanup passed |
| Ruff lint and format | Passed, 21 Python files formatted |
| Source guard before this report | 51 files accepted, worktree mode |

## Repeat locally after fixes

Run these commands from the project root with the P01 environment installed.
The last command includes the slower P02 comparison and uses only a private
local copy of the official stock ZIP.

```sh
ruff check src scripts tests
ruff format --check src scripts tests
python3 scripts/guard.py --worktree
.cycles/python/bin/python3 -m unittest discover -s tests -v
CYCLES_STOCK="$HOME/Downloads/model-cycles_OS1.13.zip" .cycles/python/bin/python3 -m unittest discover -s tests -v
```
