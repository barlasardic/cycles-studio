# Changelog

## Unreleased · 2026-12-13

* Reviewed the Model:Cycles target and selected digiemu v0.4.1.
* Added verified source and wheel acquisition, offline native build, isolated
  test data and firmware-free checks for Linux x86-64.
* Added content protection, CI configuration and the project roadmap.
* Added a stock-only OS 1.13 validation worker on Linux, repeatable LCD and
  audio comparisons, sequencer checks and a disposable +Drive save test.
* Added an opt-in firmware integration test and aggregate JSON and Markdown
  output. Desktop interaction and live playback remain deferred.
* Added the P03 emulator process adapter in `src/cycles_studio`: a separate
  confined worker, a versioned bounded pipe protocol, lifecycle states,
  typed errors, deadlines, cancellation and verified teardown. Shared the
  P02 worker's runtime checks as functions without changing their behavior.
  Firmware-free and opt-in stock tests were added.

## Unreleased · 2026-12-15

* Added the optional PySide6 virtual instrument, bounded background input,
  firmware LCD and LEDs, adjustable pad strikes and stock desktop tests.
* Reworked the panel into a scalable enclosure with a single row of
  sequencer keys and a combined PITCH encoder and push switch.
* Added Audio Lab with streaming stereo WAV capture, MP3 and FLAC export,
  waveform and spectrum analysis, level meters and a private monitor FIFO.
* Added optional bounded idle acceleration, desktop pacing and a paired
  stock benchmark for PCM, LCD, LED and input timing comparisons.
* Validated the P03 fixes for input queue accounting, malformed messages,
  worker exit reporting, descriptor cleanup and the boot readiness check.
* Added explicit speaker playback to Audio Lab for one verified onboard
  analog endpoint, with bounded queues and visible losses. Failures now keep
  the player's own reason and count the queued audio they discard. Audible
  output was confirmed by the owner on one laptop.

## Unreleased · 2026-12-17

* Added the Firmware Manager: a private catalog of local packages and virtual
  devices, static comparison, managed boots and boot history.
* Added the Storage Explorer: usage, named snapshots, restore, reversible
  factory reset and integrity checks for each virtual device. Pending
  independent review.
* Commits no longer delete earlier images, and damaged images no longer block
  recovery. The storage index has a new version. Existing stores still open.
* Snapshots no longer run into an index limit. Reset and restore can always be
  undone as far as the index is concerned, and version 1 stores of any size can
  be saved. Large stores use a new index version that older code refuses.
* A read error no longer counts as damage and never moves a stored image.
  Persistent launches are refused when the disk has no room for a save.
* A save is refused, and no longer reported as successful, when an index archive
  was lost or damaged during the session.
* Replaced the stock storage test. It now saves, restarts and reloads a project
  with an edited pattern. The earlier one only created a blank project.
* Split the speaker control into Start and Stop, so a late click cannot start
  playback. A pending start can be cancelled.
* Corrected submitted-frame counts when a write fails during catch-up, and
  show the final counters after every speaker failure.
* Blocked boot while a virtual device has unsaved changes, and kept those
  edits when the catalog reloads.
* Added explicit validation states, so an earlier result is never shown as
  proof of the current file.
* Fixed catalog handling of swapped files, damaged ZIPs and interrupted
  writes. Firmware tests no longer need `PYTHONPATH`.
* A managed boot now stops if the saved device or its package changes in the
  catalog during validation.
* Adding a changed file again marks older records of the same path as
  Modified. Their catalog metadata is kept.
* Added the Debugger window: ColdFire registers with change marks, stack and
  memory views, and run, pause and timed advances. It is read-only and boots its
  own disposable stock session. Debug reads now have tests on both protocol sides.
* The Debugger notices a worker that ends while the guest is paused or halted. It
  shows registers that changed in a halt without emulated time. Tests no longer
  mistake the workspaces of other sessions for their own.
