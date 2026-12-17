# Milestone gates

| Phase | Scope and exit evidence | State |
| --- | --- | --- |
| P00 | Source, licensing and feasibility review with verified release pins and limits | Complete, source review |
| P01 | Rebuild pinned Linux runtime, verify patched behavior, run upstream suite and headless CLI | Complete, tested offline on Ubuntu x86-64 |
| P02 | Isolated stock 1.13 boot, display, input, sequence, PCM and persistent +Drive evidence | Complete, [verified stock baseline](docs/development/P02.md) on Linux x86-64 |
| P03 | Process adapter, lifecycle and error contracts tested | Complete, [independently validated](docs/development/P03.md) with stock OS 1.13 |
| P04 | Front panel with firmware-driven controls, LCD and LEDs | Complete, [independently verified](docs/development/P04.md) with Qt offscreen and stock OS 1.13 |
| P04.1 | Single-enclosure desktop instrument and integrated PITCH push | Complete, [offscreen Qt and OS 1.13](docs/development/P04.md) |
| P05 | Buffered host audio, live analysis and streaming WAV, MP3 and FLAC export | Partial, [capture and export verified](docs/development/P05-REVIEW.md), audible output continues in P05.2 |
| P05.1 | Bounded idle acceleration and desktop pacing | [Verified](docs/development/P05.1-REVIEW.md) on two short stock comparisons and two 10 s virtual monitor runs. Endurance open |
| P05.2 | Live audio playback through one explicitly selected onboard endpoint | Partial, [real-time stock delivery to an isolated null sink verified](docs/development/P05.2-REVIEW.md). Owner heard it on one laptop speaker. [Consolidated revision](docs/development/P05.2-REVIEW.md#consolidated-revision) pending independent review. Measured playback and endurance open |
| P06 | Firmware identities, compatibility, reports and session management | Complete, [independently reviewed by Codex](docs/development/P06-REVIEW.md). Static package comparison only |
| P07 | Isolated storage, snapshots, restore and reversible reset | Complete, [R1–R4 independently verified](docs/development/P07-REVIEW.md#final-independent-review). Guest file browsing unavailable |
| P08 | Virtual CPU, memory and execution debugger | Complete, [R1 and R2 independently verified](docs/development/P08-RE-REVIEW.md). [Guide](docs/development/P08.md), [report](docs/development/P08-REVIEW.md). Single steps and breakpoints unavailable |
| P09 | Reproducible guest and host metrics with separate units | Planned |
| P10 | Automated regression and endurance reports in JSON and Markdown | Planned |
| P11 | Compare compatible custom builds against validated stock | Planned |
| P12 | Review SDK integration for virtual builds only | Planned |
| P13 | Reproducible Linux distribution and license audit | Planned |
| P14 | Evaluate Windows and macOS | Deferred |
