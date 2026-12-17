# Upstream review · 13 December 2026

## Decision and evidence boundary

Use [digiemu v0.4.1](https://github.com/elekloader/digiemu/commit/f57c2f237e84b8ff91bc3adb2a2931bccf9928e9).
The release fixes a Models panel import failure in 0.4.0 and adds Linux output.
The review used the actual tagged ZIP, including the device table, Python
sources, installer, patches, tests and release files. References below resolve
within that archive. The [tagged tree](https://github.com/elekloader/digiemu/tree/v0.4.1)
is available for cross-checking. Development branch instructions can drift.
Only digiemu and Unicorn are fetched as application source dependencies.

| Project | Finding | Decision |
| --- | --- | --- |
| [elekloader/digiemu](https://github.com/elekloader/digiemu/blob/v0.4.1/README.md) | GPL-2.0-or-later. Combines real ColdFire execution with board models, a Tk launcher and firmware checks. | Reuse it as a private worker. |
| [unicorn-engine/unicorn](https://github.com/unicorn-engine/unicorn/tree/8028ec436f2d9376525352dd38ed9ed6b9f6be10) | 2.1.4, GPLv2 distribution with separately licensed files. CMake selects target backends. Its QEMU tree contains the translator patched by digiemu. | Compile m68k only. Preserve COPYING, QEMU licenses and third-party notices if distributing. |
| [elekloader](https://github.com/elekloader/elekloader) | README describes a GPL-2.0-or-later builder, shared cores and SDK with mod conflicts and stock hashes. | P12 research only. Recheck NOTICE and core credits then. |
| [Model-TG](https://github.com/TinyGregAudio/Model-TG) | MIT project code and documentation. OS 1.13 modifications include sampling and resampling. | Possible P11 comparison. No modifications or binaries imported. |
| [Modded-Cycles](https://github.com/18nelli18/Modded-Cycles) | MIT for its own work, separate third-party terms. Includes device update functionality. | Reference only. Exclude its updater and assets. |
| [digikit](https://github.com/ElekLabs/digikit) | The m-dwyer URL redirects. Current README specifies AGPL-3.0-or-later plus section 7 terms. digiemu names historical ancestor a5643ba. | Never assume the current tree has the historical license. Check provenance before redistribution. |

The last four entries are documentation and repository reviews. They were
neither built nor approved as dependencies. Their present licensing says
nothing about rights to Elektron firmware. See [NOTICE](../../NOTICE).

## Runtime review

* **Dependencies.** pyproject.toml retains the historical project name
  digitakt2. Its interpreter constraint is 3.12.x. uv.lock resolves Unicorn
  2.1.4, Capstone 5.0.7 and pypcode 4.0.0. The optional MIDI extra resolves
  python-rtmidi 1.5.8. requirements.txt includes this driver and omits
  pypcode. Use the core lock instead. No Qt or scientific packages are needed.
* **CPU.** emu/harness.py constructs a big-endian M68K Unicorn instance with
  CFV4E selected. It first calls emu/unicorn_compat.py. The probes exercise
  condition flags at hook boundaries, MAC with load and EMAC modes. The
  harness installs fast bindings and native options where available.
  emu/strict.py adds map, instruction and exception constraints. CFV4E still
  exposes features the target lacks. See [hardware notes](../hardware/MODEL_CYCLES.md).
* **Loader.** dt2/container.py reads SysEx and decodes its packed bytes.
  emu/extract.py uses dt2/elz.py for compressed sections. emu/device.py
  reads TOML profiles. emu/symbols.py resolves hooks. emu/bootstrap.py
  coordinates initial state, acceptance checks and snapshots. emu/portable.py
  manages homes, per-firmware locking and worker processes. Its reset path
  can delete data. No Studio wrapper exposes it.
* **Testing.** tools/ci/run-tests.sh launches each unittest module separately
  with tests on PYTHONPATH. The release includes 82 such modules. Examples
  cover DDR aliases, eSDHC writes, SSI transfers, panel scanning, EMAC,
  loader failures, and optional real-image regressions. Its own CI uses a
  content guard and a patched library cache. Studio CI has no firmware,
  emulator inputs, cache upload or artifact publishing.
* **Linux.** Upstream reports WSL2 and Arch experience. emu/audioout.py uses
  libpulse-simple with a writer thread. The host here exposes both Pulse
  client libraries. Tk imports succeeded. No live output or KDE session
  was exercised. A successful headless command covers only the CLI path.

## Patch review

[Installer](https://github.com/elekloader/digiemu/blob/v0.4.1/tools/install-patched-unicorn.sh)
and [patch notes](https://github.com/elekloader/digiemu/blob/v0.4.1/patches/README.md)
agree on six ordered diffs. The source commit and hashes are fixed by the
release. The native toolchain builds a shared Release library and replaces
only the private wheel's libunicorn.so.2. Stock wheel metadata alone cannot
verify behavior.

| Order | Patch suffix | Purpose |
| --- | --- | --- |
| 1 | hook-ccr-sync | Preserve lazy condition codes across SR inspection and hook stops. |
| 2 | emac-mac-load | Repair register selection, subtraction and addressing in MAC variants with loads. |
| 3 | emac-modes | Correct fractional and integer accumulator operations and mode changes. |
| 4 | fast-mem | Optimize memory access and translation cache paths. |
| 5 | digikit-accel | Native execution budgets and software-triggered eDMA. |
| 6 | digikit-speed | Reduce hook overhead, accelerate returns and fuse MAC helpers. |

The first three address correctness. All six were applied. The later main
branch's seventh AArch64 change is outside the chosen release. Future
debugging must review native options that relax PC synchronization or memory
hook exit checks before promising precise stepping or watchpoints.

## Firmware checks

[Validation guide](https://github.com/elekloader/digiemu/blob/v0.4.1/docs/FIRMWARE-CHECK.md)
and emu/fwcheck.py distinguish container parsing, a virtual bootstrap,
a settled OS, scripted execution and optional comparison. The public tree
lacks dt2/build.py. The checksum helper returns no implementation and the
checker warns about unavailable SysEx and content checksums. The broad
README wording about checksums is insufficient. A stock SHA-256 identity
gate is essential. emu/fwcompare.py chooses available parameter keys, a T1
pad on the Models, PLAY and STOP. A matching output may still be silent.
Check for nonzero PCM and visible transitions in P02. The documented stock
Cycles FlexBus violation warrants a stock self-comparison before attributing
any difference to custom code.
