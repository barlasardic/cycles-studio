# P04 · Virtual Model:Cycles front panel

Implement P04 only in this workspace. Read AGENTS.md, ROADMAP.md,
ARCHITECTURE.md, SECURITY.md and docs/development/{JOURNAL,P03}.md first.
Review current tree, pinned device profile and upstream code. Confirm
acceptance and risks in the journal before implementation. You author
the implementation and tests. Codex independently validates. No commits,
publication, physical I/O, firmware distribution, original modification,
touching user files or reading private logs. No guest runs by the author.

## Scope and architecture

* Create a compact, original PySide6/Qt Widgets desktop instrument for
  Linux CPython 3.12. Prefer an optional pinned PySide6-Essentials dependency
  in a separate frontend environment. Preserve the P01 worker and locked
  source inputs. Keep default checks usable without Qt. Supply exact setup,
  launch, offscreen and opt-in test commands. Never invent lock hashes.
* One long-lived background thread owns EmulatorSession for its lifetime.
  Use bounded input, short advance slices and coalesced latest-frame
  updates. No blocking start, stop, waits, PCM or RPC on the GUI thread.
  Handle cancellation during boot, failure, close, stop and restart.
  Keep controls unavailable until ready. Clear previous guest state on exit.
  Mark disposable storage and lack of live sound. No real-time speed claim.
* Local ZIP/SYX selection only. Route through the existing stock-only
  isolation and hash gates. Never expose the original to the worker.
  No arbitrary worker paths. No raw frames or PCM in logs, fixtures or Git.
  No host MIDI, USB, audio devices, network, device discovery or update paths.
* Extend the typed protocol minimally for real ModelPanel LED state and
  velocity 1..127 per pad strike. Keep scripted default velocity and P03
  bounded queue, release reserve and error contracts. Update previously
  unsupported LED tests with positive and malformed-message coverage.
  Derive labels and mappings from the pinned devices/model-cycles.toml.
  Review emu/modelboard.py, emu/session.py and emu/gui.py methods
  _drain_model_input and _update_leds. Only worker-side logic accesses
  emulator internals. Preserve existing runtime integrity checks.

## Instrument

Use an original, resizable light-grey instrument layout with a high-contrast
pixel-aligned LCD, clear labels, restrained accents, tactile controls and
visible focus. No copied assets. Provide 6 pads, 16 numbered trigs,
16 encoder rotations including VOLUME, PITCH push and all function keys.
Support mouse, wheel or drag, keyboard shortcuts and held combinations,
including FUNCTION. Respect focus loss, auto-repeat, release outside,
queue saturation and stop. Distinguish momentary press feedback from real
LED state. Render only guest LCD and LEDs. No synthetic success, playhead,
parameter values, placeholder screens or fabricated emulator output.
Keep host labels translatable. Do not implement P05 or a full studio shell.

## Evidence required

Add firmware-free protocol and panel tests plus offscreen GUI tests for
layout, mapping, input release and responsiveness. Never launch a real guest
in public CI. Add opt-in tests using CYCLES_STOCK for a real isolated boot,
LCD transition, velocity hits, PLAY and changing trig LEDs, STOP and cleanup.
Verify interaction through the desktop path. Skip clearly when unavailable.
Provide repeatable commands and document partial results, dependency issues
and limitations. Do not weaken previous tests. Keep P04 pending independent
review. Report files changed and any blockers.

## Local frontend environment

Codex already created the ignored .cycles/frontend environment with
CPython 3.12.14, PySide6-Essentials 6.12.1 and shiboken6 6.12.1. QtWidgets
and QtTest import in offscreen mode. Use this interpreter for GUI tests.
The two Linux x86-64 cp310-abi3 wheels in .cycles/qt-wheels were verified
against cached index metadata. Keep those local and out of Git. Document
a clean install for other machines and pin both package versions. Do not
install Qt in the emulator worker or reference any other project's venv.
