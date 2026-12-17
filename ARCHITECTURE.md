# Architecture decisions

## Present boundary

P01 installs a private CPython runtime in `.cycles/digiemu/.venv`. P02 adds
a one-shot stock test process. It has no Qt dependency or persistent session.

1. `scripts/stock.py` reads a bounded local file, checks the 1.13 digest,
   makes a mode 0400 copy, then starts a clean subprocess with a time limit.
   It verifies the input digests again before returning aggregate evidence.
2. `scripts/stock_worker.py` applies `scripts/isolation.py` before importing
   digiemu, probes enforcement and checks source and CPU compatibility. It
   adapts the virtual card timestamp call to use an open file descriptor.
3. `scripts/stock_checks.py` delegates two independent strict boots and
   scripted runs to upstream fwcheck. `scripts/stock_session.py` compares
   their output with fwcompare, samples transport LEDs and PCM, then checks
   persistence by moving only the saved card to a third clean home.
4. The parent removes temporary data on normal exit, failure and timeout.
   No raw logs, snapshots, PCM, card bytes or LCD buffers enter the result.

## P03 process adapter

`src/cycles_studio/adapter.py` is the first application service. An
`EmulatorSession` runs the P02 hash gate before creating anything, then makes
a private `/tmp/cycles-p03-*` workspace and a 0400 copy and spawns
`src/cycles_studio/worker.py` under the P01 interpreter. The worker applies
the same confinement and runtime checks through functions shared with
`scripts/stock_worker.py`. It boots with upstream `bootstrap.first_run` and
drives an upstream `Session`. `src/cycles_studio/protocol.py` defines
version 1 of the bounded pipe protocol, its limits and validation for both
sides. The parent treats every reply as untrusted, never takes a path from
the worker and never reads the worker log. It owns deadlines, cancellation,
teardown, input re-hashing and workspace removal. See
[P03](docs/development/P03.md) for states, operations and errors.

## P04 virtual panel

The optional Qt environment is separate from the worker. The Qt thread
reads the pinned presentation profile through standard-library TOML,
handles local input and reads the latest immutable view. A long-lived
controller thread owns successive adapters, coalesces published frames
and bounds input work. Stop and window close cancel boot or request
adapter teardown. The view clears while teardown proceeds. The desktop
uses two additions to the worker protocol, optional per-pad velocity on
press and a read of lit panel IDs. See [P04](docs/development/P04.md) for
setup and the display and input contracts.

## P05 Audio Lab

The same session owner drains the existing PCM RPC after advance when
audio is enabled. A separate bounded host consumer handles analysis,
streaming WAV capture, FFmpeg export and the optional private monitor
FIFO. Qt polls one latest audio snapshot. The monitor has no device or
audio-server connection. See [P05](docs/development/P05.md).

## P05.2 speaker output

The same host audio thread can feed one `aplay` child through a bounded
queue and a nonblocking pipe, paced like the monitor. `audio_playback.py`
owns endpoint validation, the private ALSA configuration and the child. A
speaker failure closes only the speaker. Capture, analysis and the guest
continue. Speaker requests bypass the command queue. A request changes the
published state under the engine lock, and only the audio thread ends a
session, so Qt never acts on an outdated state. The pacing layer counts each
packet as it is written. See [P05.2](docs/development/P05.2.md).

## P06 Firmware Manager

`firmware.py` owns the private SQLite catalog, package fingerprints and
static reports. It has no Qt imports and takes every stock verdict from the
existing gate. `firmware_manager.py` is the modeless window. One background
thread does all file and catalog work, and each result is stored under its own
package ID. A managed launch names the device UUID, path and SHA-256. The
adapter checks that hash against the bytes it accepted before it starts a
worker. An optional persistent +Drive is addressed by the same UUID. See
[P06](docs/development/P06.md).

## P07 virtual storage

`storage.py` owns one private folder per device UUID. Card images are named by
SHA-256, read-only and never deleted. `index.json` names the active image and
the snapshots and is replaced atomically. Snapshots that no longer fit move to
chained archives named by SHA-256, which the index commits by naming the newest.
`DriveStore.lease` takes an exclusive
lock and is the only way to write. `DriveStore.view` reads the last commit
without a lock and creates nothing. The adapter holds the lease for a whole
persistent session, stages a verified copy, which also checks that a save would
fit, and publishes the new card only after a clean stop. `storage_explorer.py` is the modeless window. It calls
`DriveStore` from one background thread and stores each result under its own
device ID. See [P07](docs/development/P07.md).

## P08 virtual debugger

`debugger.py` is a modeless window with its own session, separate from the
instrument's. One thread per start creates the `EmulatorSession` with
`debug=True`, runs it in 20 ms slices and tears it down. Each immutable reading
is sent together with the thread that took it, and the window drops readings of
any other session. The worker answers two bounded reads between advances,
`debug_registers` and `debug_memory`. It decides on its own whether the session
may be inspected and whether a page is mapped. No write, step, breakpoint or
dump operation exists. While the guest rests, the same thread checks the worker
process with `check_worker`, which sends no request. See [P08](docs/development/P08.md).

## P05.1 interactive execution

The parent passes one validated execution mode through its private
worker environment. The worker accepts the baseline or an opt-in
bounded idle optimization on a settled stock session. The latter uses
the pinned fast stepper's private block counters. It temporarily
substitutes the session builder inside the isolated process and restores
it immediately after construction. Recheck the idle hook, block accounting
and UART completion semantics before changing digiemu revisions. A
wall-clock deadline in the desktop controller limits how far ahead
the guest can run. Headless adapter calls remain unpaced.

## Target boundaries

| Owner | Responsibility and proposed boundary |
| --- | --- |
| Desktop | Qt on its own event loop, translated labels, presentation and input mapping. No Unicorn imports or direct memory access. |
| Application services | Own device identity, session policy, command correlation, cancellation and logs. Report unsupported features explicitly. |
| Emulator adapter | One isolated worker per device. Versioned IPC for start, stop, load, state, input, diagnostics and test runs. Return typed failures and detect worker death. |
| Device model | Reuse digiemu TOML and board modules for coordinates, input and LCD/LED updates. Avoid duplicate firmware logic. |
| Firmware | Accept a verified read-only stock source, hash before and after copying, separate provenance for future custom inputs. |
| Virtual storage | Single writer per device. Commit only after stop and flush. Snapshot whole card images. Each boot gets a copy in a new home. |
| Audio | Transfer numbered PCM blocks through a bounded queue. Track drops. A separate consumer handles analysis, disk streaming and host FFmpeg encoding. |
| Debugger | P08 issues paused-state queries in the worker. Verify exact hook semantics before offering breakpoints or steps. |
| Profiler | Label host resources, guest estimates, clock model, sample deadlines and storage latencies separately. |
| Test automation | Use the same worker commands headlessly. Record versioned conditions, expectations, observations, skips and failures. |

### Why a process boundary

A native fault should end one emulation worker without taking the desktop
with it. Keep control messages distinct from replaceable LCD frames and
loss-sensitive audio. On failure preserve diagnostics, close queues and
quarantine incomplete storage. A subprocess alone cannot block device access.
P02 uses the restricted Linux worker described in [SECURITY.md](SECURITY.md).
Reassess its boundary before adding worker capabilities or custom firmware.

### Scope decisions

Reuse the release loader, signedness and timing fixes, peripheral models and
firmware comparison tools. P05 reads 16-bit samples after digiemu's SSI
conversion. Pre-conversion analysis remains open. MP3 encoding runs on the host.
Embedded recording in Cycles OS is a separate future project and is never
required to run Studio. No GPU acceleration is assumed.
