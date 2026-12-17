# Feasibility decision · P00

This is the original plan. See [P02 results](../development/P02.md) for the
tested Linux confinement policy, stock evidence and remaining gaps. The
device-free VM remains the route for direct upstream commands.

**Proceed to a controlled stock baseline after isolation is available.**
The execution engine is viable on this x86-64 Ubuntu host. The two final
builds produced the same library and ran real guest-instruction probes. The
project can reuse upstream peripheral and boot code. The remaining uncertainty
is end-to-end firmware behavior on the target desktop.

| Question | Evidence | Open gate |
| --- | --- | --- |
| Can Linux build and load the patched backend? | Verified locally with CPython 3.12.14, GCC 15.2 and CMake 4.2.3. | Repeat on a clean Kubuntu image with comparable versions. |
| Does it model the requested instrument? | Device table, Models panel and board, TX-only audio and storage tests exist and were exercised without firmware. | Verify LCD, pads, encoders, LEDs and sequencing against a private boot. |
| Will audio work in real time? | A native SSI sink and PulseAudio client exist. | Measure sustained frame delivery, underruns and latency inside an isolated guest. No host speed extrapolation. |
| Will projects survive restarts? | File-backed storage and snapshots exist. | Compare a saved project after closing and reopening the same private home and after restoring a copy. |
| Can we distribute a build now? | Source is separable from user data and third-party imports. | No release yet. Audit licenses, provenance, corresponding source and clean-machine installation. |

## P02 acceptance plan

1. Establish a disposable VM without device passthrough. Confirm the private,
   read-only stock copy matches the profile. Reject other hashes.
2. Record host and guest versions, backend revision, native digest and cold
   boot time. Require the mount check, a settled LCD and no unhandled errors.
3. Repeat the same input sequence from equivalent independent homes. Record
   change-sensitive LCD hashes, LED changes, pad responses, transport progress,
   nonzero stereo PCM and sample counts. Keep raw captures private.
4. Run the upstream stock comparison. Review warnings and expected stock
   behavior. Separate unsupported coverage from actual differences.
5. Test persistence and rollback on a copied virtual home. Recheck the
   original digest. Do not begin custom OS work until results are repeatable.

References are collected in [upstream analysis](UPSTREAM_ANALYSIS.md).
The [session report](../development/SESSION.md) records failures and skips.
