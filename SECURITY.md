# Security and hardware policy

Never use a physical instrument as a development target. Do not discover
hardware, attach USB or MIDI transports, send updates, modify bootloaders
or implement device writers. Emulator success gives no hardware guarantee.
Reject changes that weaken these boundaries.

Use only the verified sources and an unprivileged user. Never expose secrets
or devices to guest code. The P01 scripts run reviewed, firmware-free code
and synthetic tests. Never load third-party snapshots or run unknown images.

## P02 trust boundary

Only the pinned 1.13 hash is eligible. The worker runs with Python isolation,
a minimal environment, private logs, closed unrelated descriptors, disabled
core dumps and no inherited device handles. Linux Landlock limits file reads
to the worker, runtime libraries, temporary input and scratch. File creation,
content writes and removal are confined to scratch. The parent opens the log.
A seccomp allowlist excludes device ioctls, sockets, process creation and
execution. The probe checks denial of protected directories, socket creation
and new input files before emulator startup. A failed probe blocks the run.

## P03 worker

The P03 worker uses the same gate, copy layout, Landlock and seccomp
policy and runtime digest as P02. It adds read access only to
`src/cycles_studio`. Its protocol uses two pipes the parent creates before
spawning, so the seccomp ban on sockets, pipes and process creation is
unchanged. Worker replies carry codes and bounded data, never text or paths,
and the parent validates them. The parent never reads the private worker log
and removes it with the workspace. A worker that breaks the protocol,
misses a deadline or exits early is killed. The worker requests SIGKILL when
its parent thread exits.

## P05.2 speaker output

The worker keeps its isolation and has no audio device access. Only the
frontend can start a player, after the user names one endpoint and selects
Start Speakers. It accepts a built-in PCI analog output under
`snd_hda_intel` and refuses USB, removable and HDMI routes, so a USB
instrument cannot be selected. The player gets a private ALSA configuration
with no default device. Guest audio is written only while the player holds
the verified device node. Studio never lists devices. Every session needs its
own Start Speakers action. Stopping, or closing the Audio Lab, cancels a start
that is still pending.

## P06 firmware catalog

The catalog stores paths, names, hashes and boot outcomes, never firmware
bytes. Its folder must be mode 0700 and its file 0600, both owned by the user
and outside the checkout, or Studio refuses to use them. Package files are
opened read-only without following a final link. A catalog entry or a
displayed state never authorizes a boot. Each launch runs the stock gate again
and the adapter rejects bytes that differ from the validated SHA-256. Reports
leave out local paths, but the catalog itself contains them.

## Persistent virtual storage (P07)

A +Drive store lives in the user's state folder and is refused inside the
checkout. Folders are mode 0700, the index 0600, images and index archives
0400, all owned by the user. Group and other access is refused. Links, hard links, special files, malformed identifiers and
unknown index fields are refused. The worker never sees the store. It gets a
verified copy in its private workspace, and only the card file is taken back
after a clean stop with unchanged firmware hashes. An image is used only if
its content matches its SHA-256, and so is an index archive. Images hold factory content and the user's
projects, so never share or commit them. The hashes detect damage. They do not
protect against someone who can write to the user's files.

## Virtual debugger (P08)

Inspection is off unless the debugger window starts the session. The adapter and
the worker each refuse it for a probe, the bounded idle mode or a persistent
+Drive. The worker answers two reads: 18 registers, and at most 256 bytes from
canonical DDR pages that the guest has already mapped. Nothing writes guest state.
Guest values stay in the window and the two processes. They cannot be selected or
copied, and a failed read is not traced to the worker's log. A screenshot, or
another process of the same user, can still capture them. Confinement, the stock
gate and the boot checks are unchanged.

## Trust assumptions

Trust the host kernel, Python installation, local source, dependencies and
pinned guest. This policy permits native JIT execution, some metadata queries
and descriptor-based timestamps. It cannot protect against malicious local
code, resource exhaustion or kernel defects. Never generalize this permission
to untrusted firmware. Raw upstream entry points bypass these restrictions
and require a separate disposable VM with no passthrough. If the parent is
killed abruptly, a private temporary directory may remain. Confirm the worker
has exited and identify the exact test directory before removing it.

Keep firmware, decoded sections, screenshots, dumps, audio, card images,
sessions and reports outside the source tree. Treat hashes and logs as
potentially sensitive when sharing. Keep original data immutable. Stop workers
and preserve independent complete copies before changing virtual storage.

Report defects privately to the project owner with a sanitized reproducer,
host versions and revision pins. Do not attach copyrighted material or private
paths. No public security contact has been designated.
