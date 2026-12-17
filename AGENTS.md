# Cycles Studio development rules

This is the independent emulator environment in the wider Cycles OS project.
Before each milestone read this file and ROADMAP.md, inspect repository state,
review the pinned code, list risks and write acceptance criteria in the journal.
Build one testable increment. Run its checks, update status and limitations and
record failures, assumptions and evidence. Partial or skipped work stays open.
Never commit, push, merge or publish without explicit authorization.

* Work entirely on virtual devices. Never target the owner's instrument, enumerate
  devices, enable host MIDI/USB, send updates, modify a bootloader or add flashing.
  Use private temporary directories. Never overwrite originals or stock data.
  Isolate firmware runs from host devices. Require explicit reversible storage changes.
* No Elektron firmware, extracts, images, snapshots, recordings or proprietary
  assets in Git, logs sent for review or CI artifacts. Guard the Git index.
* Reuse digiemu and its patched engine. No stock Unicorn substitution, fake
  states or synthetic success. Report absent firmware as blocked or skipped.
  Emulation cannot establish physical safety.
* Keep GPL and third-party notices intact. Lock inputs and review changes before
  updating pins. No GUI work until its milestone. Keep the worker separate.
