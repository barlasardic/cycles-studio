# What the evidence does and does not cover

## Firmware-free P01 checks

A release build of patched m68k, five semantic probes, the empty-home list
command, synthetic Model panel input and the firmware-independent upstream
suite ran on x86-64 Ubuntu. See [results](../development/SESSION.md) for skips.
Host MIDI bindings were absent. No USB device, physical instrument, firmware,
GUI or live audio stream was used.

## Stock OS 1.13

See [P02](../development/P02.md) for local cold boots, control and LCD
transitions, SSI PCM, the factory sequence and project save evidence.
Only selected controls were exercised. A two-second sequence cannot establish
long-term timing stability or recording quality. Project slot occupancy does
not verify every saved field or the integrity of arbitrary user projects.
The home is discarded, so this command cannot save your work across launches.

Standalone strict mode reports three writes to unmapped FlexBus addresses
in the stock boot ladder. Compare against the pinned findings. The strict
monitor also lists DSPI 1, I2C 0 and ADC as unmodelled during the scripted
run. Some register behavior is stubbed or intercepted by the board. Results
apply to this firmware, script and emulator revision. The timed clock is a
model. Live PulseAudio delivery and physical audio are outside these tests.

## P03 adapter

Validated on Linux x86-64 with stock OS 1.13. Input accounting depends on
private fields of the pinned ModelPanel. Recheck queue semantics before
changing the upstream revision. The interactive session runs upstream
Session defaults without the strict monitor or the cycle clock. The P04
desktop supplies per-strike velocity. Scripted presses default to 100.
Emulated time moves only on request, at most one second
per call. The worker keeps the latest LCD frame and two seconds of PCM and
counts dropped frames. P04 displays the latest LCD and mapped LED states.
Short transitions may be coalesced. MIDI, USB and custom firmware remain unsupported.
Debugging is read-only and waits for a second independent review. The guest pauses only
between advances. Single steps and breakpoints are unavailable. Registers other
than D0–D7, A0–A7, PC and SR, and memory outside mapped canonical DDR, cannot be
viewed. The guest runs slower than real time in the baseline mode it requires.
Persistent storage is saved only by a clean stop. A crash, or a disk that
fills up during a session, loses that session's changes but keeps earlier saves.
Every changed session adds an image, and Studio never deletes one. Projects,
patterns and sounds inside a card cannot be browsed.

## Known gaps

* MODELS.md excludes USB audio, USB MIDI, Power Handle behavior beyond the
  limited power check, and changing pressure after a pad strike. SSI has
  no input channel in this profile.
* The virtual codec retains registers. PIT1 polling completes immediately.
  Boot delays, peripheral readiness and some interrupts use approximations.
  The general harness may map unknown memory. Strict checks improve coverage
  but cannot establish full hardware equivalence.
* No cache-coherency simulation. DDR aliases share bytes when configured.
  Internal SRAM wraparound and saturated EMAC behavior have limitations.
  Timing and instruction budgets cannot measure physical CPU utilization.
* The public firmware checker lacks two checksum functions. It cannot
  validate every execution path or the physical update sequence. Never
  infer hardware safety or compatibility from a pass.
* The Linux confinement policy supports this one known image. See
  [security assumptions](../../SECURITY.md). It has no approval for custom
  or untrusted firmware. Do not run raw upstream tools on a host with devices.
* The Qt frontend covers the virtual instrument, Audio Lab and Firmware Manager. Tests ran
  offscreen. KDE desktop interaction, Windows and macOS remain unverified.

Sources include the tagged [Models notes](https://github.com/elekloader/digiemu/blob/v0.4.1/MODELS.md),
[status](https://github.com/elekloader/digiemu/blob/v0.4.1/docs/STATUS.md)
and [validation limits](https://github.com/elekloader/digiemu/blob/v0.4.1/docs/FIRMWARE-CHECK.md).


## P05 Audio Lab

Host capture uses the worker's 48 kHz s16le stereo stream. Analysis and
export take place outside the guest. The optional monitor provides raw
PCM through a private FIFO and can underrun when emulation is slower
than wall time. The app never chooses a host audio device.
See [P05](../development/P05.md) for capture and export limitations.

P05.2 can open one onboard analog endpoint that the user names and starts.
Stock delivery was measured only into an ALSA null sink, for two five-second
windows. The owner heard it on one laptop speaker, without measurements.
Sound quality, hardware clock drift, real ALSA underruns, latency and long
sessions are untested. See [P05.2](../development/P05.2-REVIEW.md).

Submitted speaker frames were accepted by the player's pipe. That does not
show that they were heard. Guest audio produced while the player is still
opening is neither played nor counted.

## P06 Firmware Manager

Package comparison covers catalog records: hash, size, type and stock
identity. It does not run or compare firmware behavior, unpack sections or
read version numbers from unknown packages. Only stock OS 1.13 is recognized.
A validation state describes the file at the time of the check. See
[P06](../development/P06.md).
