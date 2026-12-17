# Development journal

## 2026-12-13 · P00

Initial tree had no source or project instructions on disk. Git metadata could not
be initialized here. Acceptance requires identifying all six upstream projects,
locking an appropriate release, checking real source against its documentation,
and separating source evidence from results that require the instrument OS.
Risks include upstream drift, native CPU semantics, MIDI access, licensing and
mistaking a firmware check for a guarantee. The browser supplied release archives
after shell DNS failure. Tagged digiemu has six patches, while main describes
seven. Prefer the release with the Models launch fix and Linux PulseAudio.

## 2026-12-13 · P01 entry

Require a fresh hash-checked build with CPython 3.12, local patched m68k,
semantic checks, the firmware-free upstream runner and empty-home CLI. Require
guard and negative tests. Record host specifics and all skips. A managed
interpreter and locked wheel files can substitute for network resolution.
Keep the upstream installer responsible for patching, building and replacing
the private library. No physical I/O, firmware boot or desktop in this phase.

## Findings and decisions

The stock shell interpreter lacked the pinned dependencies. Browser downloads
recovered the official source ZIPs, managed Python and locked wheels. The
installer was reused with a verified archive input. Two first builds differed.
strings and cmp showed that random temporary paths entered GCC diagnostics.
A compiler prefix map produced identical final shared libraries on this host.

The first 3.12 suite lacked python-rtmidi metadata in packaging tests.
Extracting only the four distribution records in a temporary test tree fixed
those license lookups without installing host MIDI. Its installer dry-run then
looked for a local venv in the clean tree. Setting upstream's PYTHON variable
to the actual interpreter fixed it. No test code or expectations were changed.

P00 and P01 met their scoped gates. Open questions include repeatability on
another toolchain, the compiler warnings, desktop integration, full isolation,
stock behavior, audio deadlines and license review before distribution.
See [session evidence](SESSION.md).

## 2026-12-13 · P02 entry

Read the roadmap and rules, inspected the tree and reviewed pinned fwcheck,
fwcompare, bootstrap, session, modelboard, esdhc and snapshot code. The user
has a local ZIP with a matching 1.13 hash. Git metadata is still read-only.
The bwrap namespace test failed and QEMU has no accessible host kernel here.
P01's proposed VM was an implementation choice. Test an alternative local
boundary for this one known stock hash only, using Linux Landlock and seccomp
to deny host devices, networking, process creation and writes outside fresh
scratch. Reject missing enforcement or unexpected runtime. Never pass the
original to the worker. Risks include inherited handles, stale snapshots,
unmodeled behavior, false positives from silence and pairing old RAM with a
changed card.

Acceptance requires a verified isolation probe before guest execution, two
independent cold starts, strict stock self-comparison (including known
violations), mount acceptance and nonblank LCD changes, key, encoder and pad
responses, changing sequencer LEDs and stereo PCM during playback, plus a
virtual save, reopen and rollback check. Recheck original input integrity,
record skips and partial results explicitly and retain only aggregate evidence.

## 2026-12-13 · P02 experiments

* The local ZIP passed verification. The Linux worker probed ABI 8 and
  refused directory opens outside its read rules and socket creation.
  The launcher passes the worker a copy under a private temporary parent.
  No USB or MIDI host interface participates.
* First cold boot reached the user interface but the card flush failed
  with `PermissionError: [Errno 1] Operation not permitted` when esdhc called
  os.utime on the card pathname. Keep path timestamp operations denied.
  A worker-local proxy for esdhc.os opens the confined card for update
  and calls os.utime on its descriptor. Two subsequent boots reached the
  mount acceptance check. No upstream files changed.
* On separate disposable clones, the panel showed Project Manager after
  SETTINGS, LEVEL/DATA +1 and PITCH. Another +1 and PITCH opened the
  second slot menu. A further PITCH selected Save and produced a 4,328,448
  byte overlay. A boot of that saved card in a new home exposed the extra
  occupied-slot actions. Checked menu states locally, then discarded all
  screenshots. The three measured pixel counts per state are regression
  checks for this release only.
* A first copytree implementation tried to preserve directory timestamps
  and failed with `shutil.Error` and errno 1. Copy regular file contents
  only. Fixed a missing Path import after the first retry. A new isolated
  storage-only run confirmed save, remount, the occupied menu and rollback.
* A separate panel test saw digital silence before the T1 strike and nonzero
  left and right samples after it. The playhead completed a full ordered
  traversal. STOP changed the virtual transport LEDs. This test uses
  upstream Session defaults. The strict comparison uses fwcheck with
  high-level softfloat and bitmap helpers disabled in the scripted run.
* The optional cycle clock is expensive. Keep it separate from the regular
  P02 gate, which uses the device's instruction budget. Record the timing
  experiment separately. Avoid interpreting host elapsed time as hardware
  timing. See [P02 observations](P02.md).

## 2026-12-13 · P02 exit

The CLI returned success with matching seven-checkpoint display and complete
PCM comparisons, the exact three strict ladder findings on each cold boot,
and passing input, transport, save, card-only reboot and rollback checks.
The additional timed pair matched too. The original ZIP digest remained
unchanged. Temporary guest data was discarded. The final opt-in suite passed
16 of 16 tests in 453.137 seconds. Both source guards and Ruff passed.
P02 meets the stock-only gate. P03 is next. Unresolved questions include
live audio performance, further control coverage, project field-level
integrity, unmodelled peripherals and future custom image isolation.

## 2026-12-13 · P03 entry

Read AGENTS.md, the roadmap, architecture, security policy, P02 report and
handoff, the stock launcher, worker, checks, session and isolation code, and
pinned fwcheck prepare/check_boot/check_run, bootstrap first_run,
accept_settled and check_ram, Session, panel and modelboard input. The tree
has an empty `.git` directory, so Git is still unavailable. No firmware, user
file, download, private log or generated artifact was opened for this entry.

Scope: a Python application-facing adapter in `src/cycles_studio` that owns
one confined digiemu worker per session. Reuse `stock_bytes`, the private
0400 copy, `isolation.confine` and the P02 runtime digest and Unicorn checks
unchanged. Upstream code prints to stdout, so keep protocol traffic on two
dedicated inherited pipes and send the console only to a private log the
parent never reads. Seccomp forbids new pipes, sockets and threads in the
worker. Cancel a boot with SIGTERM, checked by first_run between chunks,
then escalate to SIGKILL.

Risks: guest-influenced replies reaching the client, unbounded PCM, frame and
input buffers, a parent blocked on a hung or dead worker, stale temporary
directories, orphaned workers, an LCD or mount check that passes on an
unfinished boot, confusing the isolation probe with a ready guest, and
weakening P02 while sharing its code.

Acceptance: reject missing and wrong firmware before any workspace or
process exists. Reject unknown protocol versions, unknown and unsupported
operations, malformed arguments and work above fixed limits on both sides.
Worker errors carry codes only, never text. Ready requires a finished
first_run, acceptance of the factory card, RAM mount flag 1 and a latched
main-UI LCD frame. Test a failure before ready, cancellation during boot,
worker death, deadline expiry and repeated stop. The opt-in stock test boots
once, shows an LCD change after input and nonzero stereo PCM after a T1
strike, stops cleanly, removes its workspace and confirms both source and
copy digests. P02 tests must still pass. Independent validation by Codex is
pending. Nothing is committed or published.

## 2026-12-13 · P03 implementation

* Added `protocol.py`, `errors.py`, `adapter.py` and `worker.py` under
  `src/cycles_studio`. Moved the P02 runtime digest, read rules and card
  timestamp proxy into functions of `scripts/stock_worker.py`. The P02
  entry point calls them in its original order. The P02 probe still passes.
* Probe mode runs the real confined worker with no guest. It stops in
  `isolated`, never `ready`, so lifecycle failures can be tested without
  firmware. No fake worker or emulation stand-in was written.
* First unit run: one failure. The deadline test expected `Expired` from a
  single read. `Reader.read` deliberately returns None after each quiet
  poll slice so the caller can check cancellation. The test now loops until
  `Expired`. The adapter is unchanged.
* Also fixed before any test run: worker version errors now echo the
  request id, the LCD frame counter now counts the first latched frame,
  SIGTERM before the worker object exists now exits, and a failed graceful
  stop leaves `failed` instead of `stopped`.
* Firmware-free results: 21 unit tests passed on 3.12.14 and 3.14.4. Five
  probe lifecycle tests passed. Full discovery ran 45 tests with 4 skipped.
  The guard accepted 51 files. Ruff lint and format passed. No P03
  workspace remained.
* The author did not run `CYCLES_STOCK`, because P03 handoff rules exclude
  reading firmware. Boot to ready, LCD change, pad PCM, cancel and
  kill during boot, and digest checks are unverified until Codex runs them.

Assumptions: Session defaults match the P02 transport and storage sessions.
The idle-silence and pad assertions repeat P02 observations. They may need
adjustment if the extra ready wait changes the idle state. P03 remains open,
pending independent validation.

## 2026-12-15 · P03 review fixes, entry

Read AGENTS.md, the roadmap, `P03-REVIEW.md`, the P03 report and the
adapter, protocol, worker and tests. Also read the pinned
`emu/modelboard.py ModelPanel`, `emu/session.py` press, release, turn and
`run_ms`, `emu/device.py` wiring and `devices/model-cycles.toml`. Git is
still unavailable. No firmware, user file, download or private log was
opened. Scope is limited to the five review items and their tests.

Risks: a fix to the input bound that blocks the release of a held control
and leaves a key down. A bound that drifts from what the pinned panel
really holds, so status would be dishonest. Reading private ModelPanel
fields that a future pin could rename. A broadened exception handler that
hides adapter bugs as protocol errors. A stop path that reports failure
for a normal stop, or loses cleanup. Closing a descriptor twice and
hitting an unrelated file that reused its number. Changing P02 behavior.

Acceptance: pending input is read from the actual panel queues, including
outstanding encoder transitions, and is not reset by an advance. Inputs are
refused above 32 queued changes across any number of advances. A release of
a control whose last wanted state is down is accepted above the limit,
at most once per control. Status equals the panel queue. Single-command
limits are unchanged. `check_event` and `check_reply` raise only Violation
or Refusal for any JSON value, including a list event name and an integer
of 10**400. The adapter turns those into ProtocolError. A worker that died
before `stop()` leaves FAILED with WorkerDied and its exit code, in either
call order and when the death races with the stop request, with the
workspace removed and the report idempotent. One owner closes each pipe
descriptor exactly once, on explicit and fallback cleanup and on a failed
second pipe or spawn, and never closes a reused number. Ready is refused
when the guest halts in the chunk that latched the frame. Firmware-free
tests cover each item. Stock execution and the verdict stay with Codex.

## 2026-12-15 · P03 review fixes, results

* Finding 1: `worker.PanelQueue` reads the pinned ModelPanel key, pad and
  encoder queues, and `pending_inputs` is now that count. An advance no
  longer resets it. A release of a control whose last wanted state is down
  may exceed 32, once per control, up to 70 in total. Turns count one per
  detent. Single-command limits are unchanged.
* Finding 2: parent-side validators check types before lookups and compare
  integers exactly. `check_event` and `check_reply` are wrapped so that any
  other exception becomes a protocol violation. `audio_rate` now rejects
  48000.0.
* Finding 3: a worker that has exited before `stop()` sends its request is
  recorded as FAILED with WorkerDied and the exit code. A non-zero exit after
  an acknowledged stop is WorkerDied. A stop that needs a signal is
  DeadlineExceeded. Cleanup and the idempotent report are unchanged.
* Finding 4: `adapter._Resources` owns the process, the four pipe ends and
  the workspace. It is registered with the finalizer right after the
  workspace exists. It closes each descriptor once by removing it from its
  table first.
* Readiness: `Worker.await_ready` checks for a halt after each chunk.
* Failures on the way, all in new tests, none in the fixes: one case
  expected a refusal after ten scans had freed three slots, and one
  miscounted fills that end on a reserved release. A hand review of the
  rewritten stock assertion found a fill that queued two changes per free
  slot, and holds of FUNCTION or BACK while PAGE toggled. That assertion now
  uses PAGE only. Its sequence was replayed on the worker and panel harness
  and drained to zero.
* Evidence: 29 unit tests passed on 3.12.14 and 3.14.4. Ten probe
  lifecycle tests passed. Eight worker and panel tests passed under the P01
  runtime. Discovery ran 67 tests with 12 skipped. The guard accepted 53
  files. Ruff passed. No workspace or pinned-tree bytecode remained.

Assumptions: the private ModelPanel fields stay as pinned. A different pin
fails closed at boot. Panel-level tests do not show how the firmware handles
the queued input. The stock assertions were not run by the author.
Independent validation and the verdict stay with Codex. P03 remains open.

## 2026-12-15 · P03 independent review and exit

Rechecked the pinned panel queues, confinement, lifecycle, protocol and
readiness changes against the earlier findings. Repeated the crash-first,
descriptor and malformed event reproductions independently. All 67 tests
passed across the outer suite, pinned runtime and two stock runs. Original
ZIP unchanged, no P02 or P03 homes remained. See [validation evidence](P03.md).
P03 is complete for this pin. Keep private panel field compatibility under
review. P04 remains planned. No implementation or tests changed in review.

## 2026-12-15 · P04 entry

Read AGENTS.md, ROADMAP.md and the P03 validation. No Git metadata is
available here. Reviewed the pinned Model:Cycles profile, ModelPanel,
Session and the GUI input and LED paths. The P03 confinement probe passed
on Landlock ABI 8. PySide6 is absent from both host and project Python.
The worker remains independent of desktop libraries.

Risks include blocking the Qt loop during cold boot, releasing a held key
under load or focus loss, stale LCD and LED data after restart, and making
unverified claims about audio or wall-clock speed. Keep the stock boundary.
Acceptance requires an actual nonblocking desktop session, the profile's
38 controls and 16 rotations, a legible 128 x 64 guest LCD, firmware-driven
LEDs, per-strike pad velocity, offscreen tests and independent stock tests
covering input, PLAY progression, STOP and cleanup. Preserve P03 regression
coverage. P05 audio output stays deferred. P04 remains open.

### P04 environment probe

Claude Code reported EAI_AGAIN while contacting the API. No implementation
was obtained in that attempt. Found cached Linux cp310-abi3 wheels, checked
both SHA-256 values against cached index metadata and installed them with
uv offline into a separate ignored .cycles/frontend environment. CPython
3.12.14 imported QtWidgets and QtTest, initialized the offscreen platform
and passed uv pip check. This is environment evidence only.

* PySide6-Essentials 6.12.1 — a00502f8690532b30eb5a40fc2b9268cb43448c668030812f29b542c09f5cec2
* shiboken6 6.12.1 — d03e14ac31e1c14929ac3962120000165a14d87ffef518c6b06457786c1b6f03

### P04 implementation and author checks

Added the optional Qt instrument, its long-lived session owner and the
version 1 additions for real LED IDs and pad velocity. The screen and
lamps show guest output. Host press feedback is separate. The panel
reads the pinned TOML profile and uses the existing private stock copy,
hash checks and confined worker.

Offscreen discovery under CPython 3.12.14 and Qt 6.12.1 passed with 78
tests discovered and 15 outer skips. Ten of those panel/readiness cases
passed in the P01 runner, and five firmware cases were intentionally
skipped. Ruff passed on 25 Python files, and the worktree guard accepted
58 files. An overlapping host discovery run hit the existing P03 probe
test's global temporary-directory comparison during a concurrent
session. Run probe discovery serially. Git metadata is unavailable in
the author environment.

The [P04 test commands](P04.md) include the separate opt-in Qt stock
scenario. No guest was run by the author. Stock desktop behavior and
the milestone verdict remain pending independent validation. Live audio
and wall-clock performance were not measured.

## 2026-12-15 · P04 independent verdict

P04 passed. The second authoring route was GPT-6.2 Sol at medium effort
with independent Codex review. Checked LED mapping and velocity against
the pinned panel, reviewed the background controller, and confirmed
separate integrity failure reporting and cleanup. All 78 tests passed
across runs. Both host and Qt discovery passed serially. Reproduced
different T1 PCM peaks with the adapter independently of the desktop
test. The ZIP hash stayed unchanged. See [P04](P04.md). Real-time host
sound and playback monitoring remain P05 work. No physical target used.

## P04.1 · Panel industrial design

Reviewed AGENTS.md, the roadmap, the verified P04 implementation and the
pinned panel profile. P04.1 precedes P05 and changes the Qt presentation
and the PITCH widget interaction. Acceptance requires a single resizable
instrument enclosure, readable physical groupings, 16 trigs in one row,
six pads, legible guest LCD at the minimum window size, and one integrated
PITCH push/rotation control. Preserve profile mappings, keyboard access,
held combinations, guest-only LEDs, cancellation and the stock boundary.
Risks are clipping at small sizes, indistinct focus and confusing a PITCH
drag with a push. Verify geometry and input with the Qt offscreen tests.
Guest execution and hardware are excluded from the author checks.

P04.1 replaces the separate panels with a custom-painted enclosure and
adds mouse click, hold and drag handling to the existing PITCH encoder.
Verified idle renders at 1090 × 765 and 760 × 600. The offscreen tests
verify one-row pad and trig geometry, pixel-aligned LCD rendering at
minimum size, and PITCH tap, drag, held rotation and deactivation release.
Firmware-free discovery passed with 79 tests, 15 outer skips, and the
pinned runtime launcher passed the 10 panel/readiness cases within those
skips. The remaining 5 skips require stock firmware. Ruff and the 59-file
worktree guard passed. No guest was run by the author.

## P05 · Audio Lab entry

Reviewed AGENTS.md, the roadmap, P04 session ownership and the existing
bounded PCM reply. P05 consumes only the confined worker's s16le stereo
stream. Acceptance requires a modeless desktop tool, bounded delivery and
analysis, streaming exclusive WAV capture, host FFmpeg MP3/FLAC exports,
visible levels, spectrum, duration and losses, and safe stop/restart.
Risks are queue growth, stale PCM after enabling, partial or overwritten
outputs, slow encoder shutdown and physical fallback from a shared audio
server. Verify with synthetic PCM and opt-in stock automation. Author
checks exclude real guests and audio devices.

P05 author checks passed in both discovery environments. Qt offscreen
discovered 87 tests, passed 71 directly and skipped 16. Ten skipped
panel/readiness tests passed through the pinned runtime launcher.
The six remaining Qt skips require stock firmware. Host discovery
passed 63 directly with 24 skips, including the eight Qt-only synthetic
desktop tests. Ruff checked and formatted 30 Python files. The worktree
guard accepted 65 files. Synthetic tests wrote only private, temporary
audio outputs and exercised the monitor using a private FIFO reader.
No guest, audio service or hardware was contacted by the author.

## 2026-12-15 · Independent P04.1 and P05 review

The instrument passed the OS 1.13 desktop checks. The reviewer reproduced
and verified a fix for an Escape dismissal that left audio running. A
private PipeWire daemon could not bind in this environment. The virtual
monitor uses a private FIFO with no physical routing. Analysis, WAV,
MP3 and FLAC passed with stock audio. An independent two-second guest
probe measured 0.229× speed and 327 monitor underruns. The WAV matched
the guest PCM exactly. Keep P05 partial until continuous playback can
be validated. See [the measurements and tests](P05-REVIEW.md).

## P05.1 · Real-time emulation entry

Reviewed AGENTS.md, the roadmap, P05 review, confined Studio session and
pinned digiemu Session, longrun and Unicorn native speed options. The live
upstream GUI skips recognized idle spins and avoids PC reconstruction on
normal memory hooks. The former can move a scheduler yield within a timer
step, and the latter requires hooks that do not inspect the accessing PC.
Acceptance requires measured wall time by produced PCM frames, a fresh
stock boot per arm, PCM and observed LCD/LED equality checks, identical
command schedule and queue observations, and verified cleanup. Evaluate
mode differences separately before using a candidate for normal playback.
Preserve the stock gate, isolation, timers, input and audio rates. Report
any remaining speed deficit or equivalence failure, and keep the default
session available. Author checks will use firmware-free fixtures only.

## 2026-12-15 · P05.1 independent verdict

Rejected unrestricted idle credit and the combined fast path because the
stock stream and input timing changed. Restoring the yield boundary kept
all seven observations equal in both runs. Final speed rose from 0.242×
to 1.528× unpaced. After an initial failed pacing trial, the revised
private monitor delivered 480,000 frames twice in ten-second windows
with zero reported drops and underruns. Keep the acceleration opt-in.
Long-run and audible output validation remain open. No devices accessed.
See [P05.1 independent review](P05.1-REVIEW.md) for scope and commands.

## P05.2 · Live Audio Playback entry

Reviewed AGENTS.md, ROADMAP.md, the P05 and P05.1 virtual monitor findings,
and the pinned digiemu audio output source. Studio will use the confined
worker's existing stereo PCM stream and will keep host output in the
frontend. Risks are implicit routing, a wrong or changed endpoint, stale
audio, receiver backpressure, subprocess failure and audio continuing
after stop. Acceptance requires an explicit supported local endpoint,
no default route, bounded asynchronous delivery, visible output state and
losses, and cleanup on toggle, failure, audio disable and session close.
Author checks use synthetic PCM and private sinks. An opt-in independent
stock check sends genuine PCM only to a private sink. Audible output
requires a separate explicitly authorized check and remains unverified.

## P06 · Firmware Manager entry

Reviewed AGENTS.md, ROADMAP.md, the stock gate in scripts/stock.py, the
desktop controller and adapter, and pinned upstream firmware-check and
comparison code. P06 covers local identity and selection. Acceptance
requires SHA-256 reporting for local ZIP/SYX packages, the existing
1.13 stock gate for compatibility, blocked unverified inputs, stable
virtual-device UUIDs, opt-in private catalog metadata, sanitized managed
boot history and explicit launch through the isolated desktop controller.
Verify replacement detection, comparison, persistence, UI responsiveness
and recovery with synthetic inputs. Validating an official source is an
independent opt-in check. Risks include substituted paths, broad file
permissions, stale UI selection, lost writes and confusing static
validation with an emulated boot. The upstream runtime comparison and
container analysis are outside this milestone.

## P07 · Private virtual +Drive entry

Reviewed AGENTS.md, ROADMAP.md, P02 stock storage assertions, and the pinned
bootstrap, eMMC flush and session cleanup paths. Risks are concurrent
writers, partial writes, tampered or substituted files, accidental
initialization of existing guest data and leaking guest artifacts. Acceptance
requires disposable defaults, explicit persistent launch by managed device
UUID, a parent-owned lease, bounded sparse card copies, verified fresh
reopen without imported emulator state, and reversible snapshots, restore
and reset outside the checkout. Failed boot, invalid files and ungraceful
stop must preserve the last committed card. Synthetic tests cover storage
transactions and tamper checks. Independent opt-in stock evidence must
demonstrate saving to a virtual project slot, reopening it and rollback.
## P08 — Virtual debugger acceptance

- Enable inspection only in an explicitly opted-in, isolated baseline stock
  session with a disposable +Drive. Preserve the existing confinement and boot gate.
- Read the ColdFire D0–D7, A0–A7, PC and SR registers between worker commands.
  Read at most 256 bytes per request from already-mapped canonical DDR pages.
  An A7 view must satisfy the same range and mapping checks.
- Use bounded emulated milliseconds for advances. Inspect a stopped CPU when
  the worker is still available. Keep values in the debugger window's memory.
- Check both protocol peers and test out-of-range, unmapped, malformed and
  inactive requests. Use synthetic state for firmware-free tests and a local,
  opt-in stock check that reports only assertion results.

Risks include lazy DDR mapping, alias addresses, stale or destructive SR reads,
and GUI teardown before the worker has cleaned up. Review the pinned digiemu
memory map and patched Unicorn register behavior before exercising the worker.

## P09 · Headless metrics entry

Reviewed AGENTS.md, ROADMAP.md, the P05.1 benchmark and its independent
results, the isolated adapter and worker, and the pinned digiemu session
clock, LCD latch and stereo capture. CPU load will use child resource
accounting in a dedicated one-worker invocation. Its peak RSS will be
reported in KiB on Linux. Acceptance requires measured boot wall time,
worker CPU and RSS, elapsed guest milliseconds, elapsed host seconds,
measured PCM throughput, wall deadline misses and observed audio losses.
Use actual guest timestamps and the worker's cumulative drop counter.
Keep missed deadlines, display update counts and dropped audio frames
separate. Risks include mixing CPU scopes, treating guest scheduler time
as wall time or processor cycles, double-counting cumulative counters,
and leaking raw diagnostic data. Reports must be aggregate and private.

P05.2 author checks passed 16 targeted tests using synthetic sysfs,
synthetic PCM, private pipes and ALSA null PCM. The virtual desktop
check exercised explicit start, Escape cleanup and a killed player.
A standalone null player announced the requested format before receiving
input, so Studio can wait for endpoint verification before writing any
guest PCM. No firmware run or hardware enumeration was performed by the
author. Independent stock and audible findings are tracked separately.

## P10 · Stock regression and endurance entry

Reviewed AGENTS.md, ROADMAP.md, the P09 metrics, P02 and P05.1 stock tours,
and pinned digiemu timing, LCD and PCM collection. Risks include a false
pass on an idle LCD or silent stream, loss of temporal precision from
cumulative counters, slow or halted runs, cleanup failures and report
collisions. Acceptance requires a finite paced virtual run with pad and
transport inputs, observed PLAY and STOP LEDs, LCD changes after MACHINE
and BACK, continuous nonzero stereo PCM, drained inputs and a clean
read-only session teardown with intact source and staged firmware. Reports
must distinguish skipped, failed and passing runs, exclude raw data and
paths, and go to a fresh directory outside the checkout. Keep any stock
and endurance conclusions pending independently observed runs.
The final firmware-free run also included the nine existing offscreen
desktop tests for 25 passing checks. Ruff and the worktree guard passed.

P06 implements the explicit local catalog and modeless manager. The
existing stock gate supplies compatibility and hashes the exact source
bound at managed launch. The catalog saves metadata in an owner-private
SQLite file outside the checkout and records bounded managed status with
fixed event labels. The direct file chooser remains available. Virtual
device UUIDs bridge to opt-in P07 storage. Six focused catalog and adapter
tests and one offscreen desktop test passed. The official OS 1.13 managed
launch test skipped pending independent opt-in verification. The author
ran no guest or hardware checks.

## P13 · Local source packaging entry

Reviewed AGENTS.md, ROADMAP.md, the security policy, source and third-party
notices, pinned setup path and local pinned digiemu license. Package the
Studio source tree independently of the runtime. Risks include private or
unreviewed files entering the ZIP, symlinks, overwriting local inputs,
unstable ZIP metadata and disclosing a partially written archive. The
increment requires a deterministic ZIP from the guarded source allowlist,
preserved license and notice, verified entry names, modes and bytes, and
an exclusive destination outside the checkout. Synthetic checks cover
reproducibility and rejected paths and payloads. Distribution, a fresh
independent setup and a combined binary license audit remain open.

## 2026-12-15 · P05.2 independent review entry

Claude Code reviews P05.2, which Codex wrote. Read AGENTS.md, the roadmap,
the P05.2 guide and journal entries, the P05 and P05.1 reviews, and the
speaker, pacing, engine, Audio Lab and controller sources with their tests.
Codex had edited other milestones in this tree minutes earlier, so edits
stay within the speaker path, its tests and P05.2 documentation.

Open on entry: no independent stock evidence, no review document, no
roadmap row, and project documents that still say speaker output is absent.
The existing tests did not cover PCM content through the real player, a
stalled player, a lost route during playback or ALSA underrun counting.

Reproduced on entry: listing `/proc/PID/fd` of an exited, unreaped child
raises PermissionError. If the player exits between `poll()` and the route
check, a busy endpoint is reported as a generic I/O failure.

Acceptance: an exited player is always reported as busy or failed. Any
unverifiable route fails closed before more PCM is written. Frames queued
at a failure are counted as dropped once and the final counters stay
visible. PCM through the real player is byte-exact. A stalled player ends
in a bounded time. WAV capture survives a speaker failure. The opt-in stock
run reaches an ALSA null sink and cleans up. No hardware device is
enumerated or opened. Audible output needs explicit authorization and
stays open.

## 2026-12-16 · P05.2 independent review results

* Fixed three defects. A player exit during the route check lost its
  reason. Frames queued at a failure were counted only on one path. Final
  counters were not published. Seven player tests were added. Those for the
  three defects failed before the fixes.
* One new test first simulated the exit race with a helper that reaped the
  child early. It was corrected to miss the exit once, then see it.
* Two opt-in stock runs each delivered 240,000 guest frames to an ALSA null
  sink in 5.00 s with no gaps, underruns or drops, and cleaned up. The
  source ZIP was unchanged.
* Discovery ran 127 tests in each environment with no failures. Ruff lint
  and the guard passed. The format check flags two files from other
  milestones that this review left alone.
* No sound device was enumerated or opened. P05.2 stays partial until the
  owner authorizes an audible check. See [the review](P05.2-REVIEW.md).

## 2026-12-16 · P05.2 owner speaker check

The owner explicitly asked for the built-in speaker address and for Studio
to be started. This one-time, read-only device lookup was an exception to
the no-enumeration rule, which still applies otherwise. No USB instrument
was listed. The endpoint gate accepted the onboard analog output. The owner
played stock audio on the laptop speaker and reported "it works". Studio
exited with code 0 and left nothing running. The card mixer was at 100%
before the run, so the guide now warns about volume. No counters, duration
or quality were recorded. Measured speaker playback, endurance and a second
review of the fixes stay open.

## 2026-12-17 · P05.2 and P06 consolidated revision entry

Read AGENTS.md, the roadmap, the project documents, the P05 to P06 guides and
reviews, and the audio, firmware, desktop, panel, adapter and storage sources
with their tests. `.git` is empty, so a copy of the tree outside the project
served as the baseline. Before any change, discovery passed 127 tests in both
environments and the two direct P06 test commands failed to import.

Every reported finding was reproduced with synthetic data. Risks are a stop
that becomes a start, lost or doubled frame counts, a boot of a package other
than the one shown, an old result read as current, and changes that reach into
other milestones. Acceptance: Stop never starts playback. Submitted, dropped
and queued frames add up to the frames fed. Counters show after every failure.
Boot is blocked while the form differs from the saved device. A failed check
replaces the earlier result. Tests run without `PYTHONPATH`. Stock runs use
only a null sink and leave the source unchanged. No device is enumerated.

## 2026-12-17 · P05.2 and P06 consolidated revision results

* Fixed the seven findings and nine related faults. See the
  [P05.2 review](P05.2-REVIEW.md#consolidated-revision) and the
  [P06 report](P06-REVIEW.md).
* Added 33 tests. Discovery runs 160 tests in each environment with no
  failures. One new test was unstable at first because it ended a session
  before it had started. It was corrected and repeated.
* A new test showed that a package replaced by a directory was reported as
  unreadable. It is now reported as modified.
* Two stock speaker runs and one managed stock boot passed. The source ZIP was
  unchanged.
* `debugger.py` and `worker.py` received formatting only.
* Both milestones wait for independent Codex review. Measured speaker playback
  and long sessions stay open.

## 2026-12-17 · P06-05 and P06-06 revision

Codex reported two more P06 findings. Risks are a boot of a package that the
catalog no longer assigns to the device, and an old result read as proof of a
replaced file. Acceptance: a catalog change during validation starts nothing,
and no record shows Verified after a reading of its path found other bytes.

* Reproduced both with new tests before the fix. The launcher received
  `a.syx` after the catalog had switched to `b.syx`, and the older record of a
  changed file stayed Verified.
* The first version of one test let a failed case affect the next one. Each
  case now restores the catalog itself, and all four fail on the old code.
* The catalog is read again after validation. One reading of a path now
  updates all records of that path.
* Discovery ran 164 tests in each environment with no failures. The managed
  stock boot passed and the source ZIP was unchanged. No device was accessed.
* P06 stays pending independent Codex review. See the
  [report](P06-REVIEW.md#second-revision--p06-05-and-p06-06).

## 2026-12-17 · P07 entry

P06 passed independent Codex review. Read AGENTS.md, the roadmap, the project
documents, P02, P06, the storage, adapter, worker and firmware sources with
their tests, and the pinned `esdhc.py`, `bootstrap.py`, `ekfsformat.py` and
`tools/ekfs.py`. `.git` is empty, so a copy of the tree outside the project is
the baseline.

**Present.** `DriveStore` keeps one private, content-addressed store per device
UUID, with an exclusive lock, sparse bounded copies, an atomically replaced
index, snapshots, restore and reset with a rollback snapshot, and a command
line. The adapter stages a verified copy and commits only after a clean stop.
Launches are disposable unless the persistent option is selected.

**Missing or faulty**, reproduced on synthetic images unless noted:

* Every commit deletes the previous image when no snapshot refers to it.
* A damaged active image blocks restoring a good snapshot, a reset and the
  commit of a later session. One missing image makes `status` fail entirely.
* A crash during the first index write locks the store permanently.
* Looking at a device creates storage for it.
* Full disks, denied access and damage all give the same message. The desktop
  has no text for storage errors and calls persistent storage disposable.
* Snapshots have no time or name. There is no integrity check and no GUI.
* The stock test does not save a project. Its last key press selects **Load**
  on an empty slot, and the firmware stores a blank project named "New" there.
  This was seen on the virtual LCD. The change did survive a restart, so
  persistence was real, but a saved project or pattern was never shown.

**Risks.** Losing or replacing committed data, a new index format that locks
out existing stores, a rollback that cannot be restored, a late result shown
for another device, and stale evidence. **Acceptance.** No code path deletes a
committed image. Every injected failure leaves the last commit readable. Old
indexes load unchanged until the next commit. Damage is named and a good
snapshot can always be restored. Viewing creates nothing. The GUI thread does
no storage I/O. On real firmware, a project with an edited pattern is saved,
survives a restart, disappears after restore and after reset, and returns on
rollback. Tests use only temporary state. No device is enumerated.

**Guest files.** The pinned reader covers the ekFS sample volume. The project
and sound regions have no verified reader, so browsing stays unavailable.

## 2026-12-17 · P07 results

* Completed `DriveStore` and added the Storage Explorer. The worker, adapter
  and confinement are unchanged. See the [report](P07-REVIEW.md).
* Finding a real save took several attempts with pixel counts alone. Rendering
  the virtual LCD to a private file showed that the earlier tests confirmed
  **Load**. The stock test now checks the Save dialogs, "Save OK" and the
  reloaded pattern. P02 carries a correction.
* The firmware passed save, restart, worker kill, restore, reset and rollback
  in seven boots on a temporary device.
* Three new tests first failed because of their fixtures and were corrected.
* Known limits: changes are lost if saving fails at the end of a session,
  images are never cleaned up, and a damaged index is not repaired.
* P07 stays pending independent Codex review. P08 was not started.

## 2026-12-17 · P07 independent review plan

Reviewed the roadmap, local digiemu Card.flush and release pins. Git HEAD is
unavailable. Risks include failed image replacement, index growth and stale
desktop state. Acceptance requires readable prior commits on failure, usable
v1 migration and reversible resets, accurate UI results, and passing isolated
storage tests. Keep unverified stock and index checks open.

## 2026-12-17 · P07 independent review results

[Independent review](P07-REVİEW.md) requests changes. Reproduced blocked
rollback near the index limit, loss of the active pathname after injected
read and write failures, and late commit failure for a large v1 index.
46 firmware-free tests and the confined stock Explorer test passed. The
seven-boot test was not repeated. Git metadata unavailable. Worktree guard
passed. P07 remains open.

## 2026-12-17 · P07 revision entry

Codex requested changes in the [independent review](P07-REVİEW.md). Read it
with AGENTS.md, the roadmap, the architecture, the P07 guide and report, and
the storage, card image, adapter, desktop and Explorer sources with their
tests. `.git` is empty, so a copy of the tree outside the project is the
baseline. Before any change 46 of the 48 storage tests passed and 2 stock
tests were skipped.

**Cause, from the source.** One index file holds every snapshot, nothing can
leave it, and it is capped at 1 MiB, so each reset or restore can be the last.
Version 1 entries grow when they are converted, and the size is first checked
at the end of a session. `_verify` turns every `OSError` into "damaged", and
`publish` then renames the stored file before its replacement is ready.

**Risks.** A new index form that loses entries, hides a missing part or locks
out existing stores. A crash between two files. A refused start for a store
that could have been saved. Disk errors that block recovery from a really
damaged image. Tests weakened to fit the change.

**Acceptance.**

* At the index limit, reset and restore can be undone after another session
  and a new lease, repeatedly, and both states and all old entries stay.
* A read error never renames, replaces or marks an image. After any injected
  error or kill, a new reader can check and stage the last saved state.
* A version 1 store on either side of the old limit can be staged, saved and
  reopened with every entry. Reading it changes nothing.
* A save that cannot fit is refused before a worker starts.
* Every new test for a finding fails on the old code. Existing tests stay
  unchanged. The stock tests run again on temporary state.

## 2026-12-17 · P07 revision results

* All three findings were correct and are fixed. 14 new tests fail on the old
  code and pass now. Existing tests are unchanged. See the
  [report](P07-REVISION.md).
* Snapshots that no longer fit the index move to chained archives, so undo and
  version 1 conversion have no count limit. Read errors no longer count as
  damage. A launch is refused when a save of the present size has no room.
* Two new tests first had faults of their own: printing megabyte differences
  stalled the run, and one expected more write steps than a commit has.
* Discovery ran 218 tests in each environment with no failures, 25 skipped with
  Qt and 73 without. Ruff on the Python sources and the worktree guard passed.
* The seven-boot stock test and the stock Explorer test passed on temporary
  state. The source ZIP was unchanged. No device was accessed.
* Open: the Git index guard could not run because `.git` is empty. Power loss
  and failing disks are untested. A damaged index or archive is not repaired.
* P07 is revised and waits for independent Codex re-review. P08 was not started.

## 2026-12-17 · P07 independent re-review plan

Rechecked roadmap, local Card.flush and pins. Git metadata still unavailable.
Risks are broken archive chains, misclassified I/O failures and lost undo.
Require all three prior reproductions to pass, preserved history on repeated
rollovers and refused writes, and passing isolated storage and UI regressions.

## 2026-12-17 · P07 independent re-review results

Closed R1–R3. [R4 remains open](P07-RE-REVIEW.md). A missing head archive or
same-size corruption of an older archive after staging allowed publish to
succeed despite a failed reopen. The first chain fixture exceeded the file
limit and was rejected. Corrected fixtures reached five archives with ordered
history and working undo. Targeted tests passed 73, skipped 3. Stock tests
were not repeated. Git metadata unavailable. P08 untouched.

## 2026-12-17 · P07 second revision entry

Read AGENTS.md, the roadmap and the [re-review](P07-RE-REVIEW.md). R1 to R3 are
closed, R4 is open. A new copy of the tree is the baseline. Cause, from the
source: the archives are read once, when the lease opens the store. Before a
commit `_unchanged` reads only `index.json` again, also when the content is the
same. An archive lost during the session is therefore not noticed, and the index
then names a broken chain.

Risks are a check that misses the archives written by the same commit, a read
error reported as damage, changed bytes in a refused index, and a session that
still reports a save. Acceptance, from the review: every link of the chain is
verified before a new index is active and before an unchanged save succeeds. A
missing or altered archive gives `StorageError`, keeps the index bytes and is not
reported as saved by the adapter. After the damage is undone, the last state and
the whole history are there in the same order. The tests damage the newest, a
middle and the oldest archive after the lease and stage, and fail on the old code.

## 2026-12-17 · P07 second revision results

* R4 was correct and is fixed. Every archive is verified again before a new index
  becomes active and before an unchanged save returns. See the
  [report](P07-REVISION.md#second-revision--r4).
* Five new tests fail on the previous sources and pass now. One fixture first
  expected three archives but built four, and was corrected.
* `tests.unit.test_storage` passed 45 tests. Discovery ran 223 tests in each
  environment with no failures, 25 skipped with Qt and 73 without. Ruff on the
  Python sources and the worktree guard passed.
* The seven-boot stock test and the stock Explorer test passed again on
  temporary state. They do not use archives. No device was accessed.
* Open: the Git index guard could not run because `.git` is empty. A broken
  archive is refused, not rebuilt, and that session's changes are lost.
* P07 waits for independent Codex re-review. P08 was not started.

## 2026-12-17 · R4 independent verification plan

Read AGENTS, roadmap, pins and local digiemu Card.flush. Git metadata remains
unavailable. Risk: a stale archive chain can falsely confirm a save. Require
changed and unchanged saves to fail on lost or altered links, unchanged index
bytes, recovery of ordered history after repair and passing storage regressions.

## 2026-12-17 · R4 independent verification results

[Final review](P07-REVIEW.md#final-independent-review) closes R4 and P07.
All four injected failures preserved index bytes. Both repaired chains
retained ordered history and accepted a later save. Targeted tests passed
78, skipped 3. Ruff and worktree guard passed. Stock tests were not repeated.
Git index guard unavailable. Archive repair and guest browsing remain
unavailable. P08 was not started.

## 2026-12-17 · P08 entry

P07 passed independent review. Read AGENTS.md, the roadmap, the architecture and
security documents, the earlier [P08 acceptance](#p08--virtual-debugger-acceptance),
the debugger, adapter, worker, protocol, panel and desktop sources with their
tests, and the pinned `session.py`, `longrun.py`, `harness.py`, `fastuc.py`,
`native.py`, `unicorn_compat.py` and the patch notes. `.git` is empty, so a copy of
the tree outside the project is the baseline.

**Present and kept.** The protocol has `debug_registers` and `debug_memory` with
fixed limits. The worker and the adapter both demand an opted-in baseline stock
session with a disposable +Drive. The worker reads only mapped canonical DDR pages
and never logs a debug failure. A separate window can boot a package, advance and
read.

**Missing.** No test covers any debugger code. The window is not reachable from the
desktop and runs one session only. There is no run or pause, no change marking, no
ASCII, no stack view and no SR decoding. A long advance cannot be interrupted. An
unexpected error in its thread is not reported. Whether reads leave the guest
unchanged was never shown. Single steps and breakpoints were never assessed.

**Risks.** A read that changes the guest, above all the lazily computed SR. Values
of an old session, or from before an advance, read as current. A hung worker that
blocks closing. Raw values on the clipboard, in a log or in a test report. A control
that promises instruction steps that the engine does not give. CPU load beside a
playing instrument.

**Acceptance.** Besides the earlier list:

* Two stock sessions with the same schedule end in the same registers, memory,
  LCD and PCM, although one was inspected heavily. Only the comparison is reported.
* Every refused request leaves the session usable. A request without opt-in, before
  boot, out of range, unmapped or malformed is refused on both protocol sides.
* Pause takes effect within one short slice. Stop, close, a crash and a deadline end
  with the worker gone, the workspace removed and no guest value in the window.
* Results carry their session. A late result is never shown in another one.
* Values cannot be copied, saved or logged. Nothing writes to the guest.
* Single steps and breakpoints are measured on the pinned engine. They are offered
  only if the guest continues as without them.

### P08 result

**Implemented — pending independent Codex review.** The window, its desktop button
and tests are in place. The protocol, adapter and worker did not need a change. 252
tests ran with 0 failures, 35 skipped with Qt and 96 without. Eight stock tests
passed in 392 seconds, among them equal runs with and without inspection. The
[report](P08-REVIEW.md) lists evidence and gaps.

**Failures on the way.** The pinned engine aborted a test process that read SR
before it was ever set. A booted worker is past that point. Two widget names hid
the Qt methods `size` and `open`, and a screenshot script found it. The first
breakpoint measurement lacked a control for 5 ms of extra run time. With controls
it refuted my claim that a stop changes the guest, so the window text was corrected.

**Decided.** Single steps and breakpoints are not offered. A direct step did not
move PC. A stop at an address works, but the run loop goes on, and continuing from
the middle of a timer step is unverified.

**Open.** Codex review. A halt of real firmware was not observed. The Git index
guard could not run. P09 was not started.

## 2026-12-17 · P08 independent review plan

Reviewed roadmap, rules, release pins and local digiemu DDR and SR handling.
Git metadata unavailable. Check opt-in and bounds on both peers, no guest
changes from reads, no stale values, bounded control and teardown, and no
disclosure of readings. Run isolated Qt, patched-runtime and stock checks.
Keep skipped checks and unverified engine semantics explicit.

## 2026-12-17 · P08 independent review results

[Changes requested](P08-CODEX-REVIEW.md). R1: after a paused stock worker
exited, the window still showed readings and retained its workspace after
32 seconds. End Session detected the death and cleaned up. R2: the pinned
engine changed D7 on a synthetic halt without advancing the timer. A separate
Qt test showed stale register labels at an unchanged timestamp.

Targeted offscreen suite passed 70, skipped 30. P01 worker run passed 20,
skipped its own launcher. Two of four stock tests failed while another review
session overlapped, both passed on isolated rerun. Shared workspace checks
may explain this, but the first failure details were filtered. Concurrent
synthetic panel/debugger shutdown, Ruff on nine files and worktree guard
passed. Git index unavailable. P08 remains partial. P09 was not started.

## 2026-12-18 · P08 revision entry

Read the rules, the roadmap and the [Codex review](P08-CODEX-REVIEW.md), then the
session thread, the adapter's teardown, `session.py` and `longrun.spin`. Both
findings are confirmed in the code. A copy of the tree before this revision is the
baseline for the failing tests.

**Risks.** A liveness check that sends a request would move or disturb the guest.
Death, End Session and closing can meet, so cleanup could run twice. A check while a
request is in flight would race its own reply. Marks could be lost or invented when
time stands still.

**Acceptance.**

* R1: while paused or guest halted, a dead worker is noticed on the thread that owns
  the session without any user action. The error shows, all guest values are gone,
  the workspace is removed and a new session starts. A quiet pause sends the worker
  nothing and advances nothing. Death together with End Session or closing removes
  the workspace once.
* R2: registers that changed at an unchanged time are shown and marked, and D7, A7,
  PC, SR, its description and the start of the stack agree. Reading the same data
  again keeps the marks. The premise is tested on the pinned engine.
* Tests check only the workspaces that they created. A foreign session on the same
  computer does not fail them, and a leak of their own still does.

### P08 revision result

**Revised — pending independent Codex re-review.** R1: the owning thread checks the
worker process every 0.25 seconds at rest, without a request. R2: equal time alone no
longer counts as a repeated reading. The regression tests failed on the old code for
both. 260 tests ran with 0 failures, 37 skipped with Qt and 102 without. Nine stock
tests passed alone, and two debugger runs passed side by side. See the
[revision report](P08-REVISION.md).

**Test interference.** Reproduced: beside foreign sessions the old tests failed twice
in each of three runs, the new ones never. Tests now check only their own folders.
That the review's first stock failures had this cause is likely, not proven.

**Open.** Codex re-review. A worker that hangs at rest is noticed only at the next
command. A halt of real firmware was not observed. P09 was not started.

## 2026-12-18 · P08 independent re-review results

[Re-review](P08-RE-REVIEW.md) closes R1 and R2. The isolated stock pause,
worker death and restart test passed alongside the targeted suite (76 passed,
32 skipped). The independent same-time Qt halt check passed. P01 worker tests
passed 21 with one launcher skip. Ruff passed on seven files. The Git index
was empty. A live but unresponsive idle process still needs a command to
detect the hang. Real firmware halt remains unobserved. P08 is complete.

## 2026-12-18 · P08 independent re-review plan

Rechecked rules, roadmap, pins, digiemu spin and the unborn main branch.
Risks include stale readings, cleanup races and false workspace leak reports.
Require automatic cleanup at rest, restart, coherent same-time register and
stack updates, and reliable workspace checks during concurrent tests.
