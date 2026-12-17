# Cycles Studio

**An unofficial Elektron Model:Cycles emulation and firmware development environment.**
Independent of Elektron and of the future Cycles OS project. GPL-2.0-or-later.

Cycles Studio runs the real digiemu ColdFire backend on x86-64 Linux.
P02 adds a headless stock OS 1.13 validation command. It tests two cold
boots, LCD and controls, stereo PCM, the sequencer and a disposable project
save. P04 adds an optional virtual front panel with disposable storage.
Firmware is never bundled. Emulator results cannot establish physical hardware safety.

## Try the installed environment

From the project root, run the following after setup. The smoke command checks
the patched CPU, verifies the absence of the host MIDI binding and lists an
empty, disposable digiemu home. It accepts no firmware or device arguments.

```sh
bash scripts/check.sh smoke
python3 -m unittest discover -s tests -v
python3 scripts/guard.py --worktree
```

## Validate stock OS 1.13 locally

Use your own official ZIP or SysEx file outside this checkout. The following
command creates fresh virtual devices, saves a project on a disposable copy,
reboots from the changed card, checks the original and discards the test data.
It never opens a MIDI or USB transport. Allow several minutes.

```sh
python3 scripts/stock.py --probe
python3 scripts/stock.py --firmware "$HOME/Downloads/model-cycles_OS1.13.zip"
```

Read the [P02 results](docs/development/P02.md) before interpreting a pass.
Standalone strict checking flags three stock FlexBus writes. The paired check
requires those same findings and rejects any additional ones. A probe alone
only checks the worker, its isolation and the patched runtime.

## Process adapter (P03)

`src/cycles_studio/adapter.py` starts one confined worker per session. It
offers a lifecycle, typed errors, bounded advance, virtual keys, pads and
encoders, LCD frames and PCM blocks. Only stock 1.13 is accepted. Read
[P03](docs/development/P03.md) for the contract, unsupported operations and
test commands. Independent validation passed on Linux x86-64.

## Virtual instrument (P04)

The optional Qt desktop provides the Model:Cycles controls, the guest LCD
and its live virtual LEDs. It accepts a local stock OS 1.13 ZIP or SysEx
through the same isolated worker. See the [setup and controls](docs/development/P04.md).

## Audio Lab (P05)

Open **Audio Lab** during a virtual session for live PCM analysis, WAV
capture, FFmpeg MP3 and FLAC export, or a private virtual monitor FIFO.
See the [Audio Lab guide](docs/development/P05.md) for setup, file handling,
monitor format and tests.

## Virtual storage (P07)

Launches are disposable. To keep a virtual device's projects and patterns,
select its persistent +Drive in the Firmware Manager before booting and leave
with **End Session**. **Storage Explorer** shows the space used and creates,
restores and checks snapshots. Read [P07](docs/development/P07.md) for the
guarantees and limits.

## Virtual debugger (P08)

**Debugger** in the instrument opens a read-only view of the ColdFire
registers, stack and mapped memory. It boots its own disposable stock session,
which you can run, pause and advance by emulated milliseconds. Single steps and
breakpoints are unavailable. The [independent review](docs/development/P08-RE-REVIEW.md) closed both findings. See the
[guide](docs/development/P08.md) and [revision](docs/development/P08-REVISION.md).

## Interactive speed (P05.1)

After the [desktop setup](docs/development/P04.md), enable experimental
idle-loop acceleration for a virtual session with

```sh
PYTHONPATH=src .cycles/frontend/bin/python -B -m cycles_studio.desktop --interactive
```

Omit `--interactive` to use the original timing path for validation.
The switch does not connect a speaker, MIDI port or USB device.
See the [benchmark](docs/development/P05.1.md) and
[independent results](docs/development/P05.1-REVIEW.md).

## Live speaker playback (P05.2)

Audio Lab can send the guest's stereo stream to one onboard analog output
that you name explicitly. It never picks a device or starts by itself.
Stock audio ran at real time into a private null sink, and the owner heard
it on one laptop speaker. Quality and long sessions are unmeasured. See the [guide](docs/development/P05.2.md) and
[review](docs/development/P05.2-REVIEW.md).

## Firmware Manager (P06)

**Firmware Manager** keeps a private catalog of local ZIP and SysEx packages
with their SHA-256, and of named virtual devices that use them. Only verified
stock OS 1.13 can boot, and the exact package is checked again at each launch.
Package comparison is static. It does not compare how firmware runs. P06
passed independent review. See the
[guide](docs/development/P06.md) and [report](docs/development/P06-REVIEW.md).

## Fresh installation

Use x86-64 Linux, a Python 3.11+ bootstrap interpreter, uv 0.12.10 and the
[build prerequisites](docs/development/SETUP.md). For a connected machine use

```sh
python3 scripts/setup.py
python3 scripts/upstream_tests.py
```

The [setup guide](docs/development/SETUP.md) also gives the tested offline
procedure and the exact upstream launch commands. Use the confined stock worker
for P02. Direct upstream commands require a separate device-free VM. Never put
stock files or generated data in this repository. The owner’s instrument is
excluded from development and testing.

## Evidence and project direction

* [First session report](docs/development/SESSION.md) and [journal](docs/development/JOURNAL.md)
* [Feasibility](docs/research/FEASIBILITY.md) and [upstream review](docs/research/UPSTREAM_ANALYSIS.md)
* [Model profile](docs/hardware/MODEL_CYCLES.md) and [limitations](docs/limitations/EMULATION_LIMITATIONS.md)
* [Architecture](ARCHITECTURE.md), [roadmap](ROADMAP.md) and [contribution rules](CONTRIBUTING.md)
* [Security](SECURITY.md), [license](LICENSE) and [attribution](NOTICE)
