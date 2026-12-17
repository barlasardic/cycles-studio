# Contributing

Read AGENTS.md and the current roadmap gate. Review upstream code before
adding a component. Use small, tested changes with a journal entry. Keep
new contributions under GPL-2.0-or-later and preserve third-party credits.

Run the [setup checks](docs/development/SETUP.md) and, in a writable Git
checkout, run `python3 scripts/guard.py` after staging and before committing.
The default guard reads every index blob even when the worktree differs.
CI repeats it with read-only permissions and uploads no files. The optional
--worktree scan omits private runtime and tool caches. It cannot check Git
history. Never force-add ignored content.

The current source allowlist intentionally rejects binary assets, symlinks,
submodules, LFS pointers and files above 1 MiB. It also checks common firmware
signatures and some encoded forms. Review all diffs manually. No heuristic
can identify every proprietary fragment, especially excerpts stored as text.
Use only original synthetic fixtures in temporary directories.
