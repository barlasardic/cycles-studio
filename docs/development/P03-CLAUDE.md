# P03 implementation handoff to Claude Code

Implement Cycles Studio P03 ONLY in this working directory. You are the sole
implementation author. Codex will independently review and run all tests. Read
AGENTS.md, ROADMAP.md, ARCHITECTURE.md, SECURITY.md, docs/development/JOURNAL.md,
docs/development/P02.md, scripts/stock*.py and isolation.py, the pinned
.cycles/digiemu/emu/{fwcheck,bootstrap,session}.py relevant functions. Inspect
tree and append P03 entry with risks and acceptance before writing code. Do not
read any firmware or user files, downloads, private logs or artifacts. Use only
project text sources. No terminal, GUI, hardware, MIDI/USB, networking tools,
flashing, new dependencies, mock emulation, commits or publishing.

Implement a small real application-facing Python 3.12 backend in src/cycles_studio
with a separate isolated digiemu process. Reuse the existing stock hash gate,
immutable temp copy, Landlock/seccomp and patched runtime checks without weakening
them. Preserve P02. Provide stable lifecycle, state and typed errors, bounded
versioned pipe IPC, deadlines, safe stop/cleanup and handling worker exit. Drive
actual digiemu stock boot and session. Include virtual input, bounded advance, real
LCD and PCM data and safe diagnostics, explicit unsupported operations. Keep scope
narrow. Do not leak raw worker logs to protocol or persist private payloads. Add
firmware-free unittest coverage and opt-in CYCLES_STOCK integration exercising a
real isolated session, explicitly skip if absent. Update docs, journal and roadmap
as pending independent validation. Give exact test commands. Leave testing and final
verdict to Codex.

## Acceptance checks for independent review

- Reject missing and wrong firmware before boot. Reject unknown protocol versions,
invalid commands and excessive work requests.
- Make ready state contingent on the real guest's mount and settled LCD. Test
failure before ready, cancellation during boot, worker death and repeated stop.
- Keep all guest execution inside the existing confinement. The client may only
use bounded messages. Respect the private workspace and avoid arbitrary paths from
worker replies.
- Test one real stock boot, display changes on input, nonzero stereo PCM after a
pad strike, teardown and unchanged source digest. Use no physical output.
- Document any unsupported operations. Codex will inspect the implementation before
running the opt-in test and will send requested fixes back to you.
