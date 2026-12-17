# Cycles Studio · P00 and P01 session report

**13 December 2026 · Linux x86-64 · firmware-free validation**

P00 source review and P01 offline runtime gates passed. Git initialization
in the supplied directory is blocked by a read-only metadata mount. The
source tree is ready for a writable checkout. No commit, push, merge,
publication, hardware discovery or physical I/O was performed.

## Results

| Check | Observed result |
| --- | --- |
| Source | digiemu v0.4.1 at `f57c2f237e84b8ff91bc3adb2a2931bccf9928e9` |
| Engine | Unicorn 2.1.4 at `8028ec436f2d9376525352dd38ed9ed6b9f6be10`, six verified patches |
| Host | Ubuntu 26.04.1 LTS x86-64, Python 3.14.4 for bootstrap, uv 0.12.10, GCC 15.2.0, CMake 4.2.3, Git 2.53.0 |
| Worker | CPython 3.12.14 with Tk 9.0, Capstone 5.0.7, pypcode 4.0.0 and patched Unicorn. No rtmidi module. |
| Native build | Two clean final Release builds in different directories were byte-identical by cmp. SHA-256 of libunicorn.so.2 was `39cebcc27dfc070d12c64fed4cd64fcd60430b9b885c0c6cc24fdff0518c4c4f`. |
| Warnings | GCC emitted two discarded-const diagnostics in glib_compat.c and two possible uninitialized addr diagnostics involving qemu/m68k.h. They remain unresolved upstream risks. |
| CPU controls | All five probes passed on the patched library. A separate stock wheel failed nonzero_z_clear, count_boundary_cmp_z, emac_mac_with_load and emac_modes, exit 1 as expected. |
| CLI | emu.portable --list exited successfully with an empty temporary home. Both portable and fwcheck help loaded. |
| Upstream | 82 modules, 1,115 cases, 1,073 passed, 42 skipped, zero failures or errors in the final run. |
| Studio | 9 cases, 8 passed and one explicit P02 stock-boot skip. Ruff lint and format checks passed. |
| Content | Worktree scan and temporary Git index validation passed. Forced ignored image, disguised binary, staged/worktree mismatch and symlink detection were tested. Remote Actions was not run. |
| Stock 1.13 | BLOCKED. No local firmware was supplied. Firmware-dependent behavior, audible output and physical-device equivalence were never tested. |

The byte comparison covers one toolchain and host. Reproduction on another
distribution is still open. The upstream suite uses synthetic inputs and
includes unrelated device families. Its total cannot be interpreted as
Model:Cycles firmware coverage. The 19 modelboard tests include ADC and
velocity, quadrature, LED rows, bus behavior, codec state and TX-only SSI.
A Studio integration test also read the real profile, checked the audio
channel and memory setting, and drove the PLAY matrix bit without an OS.

## Files created

The initial directory had no project files to modify. All entries below are
new. The development runtime under .cycles is private, disposable and absent
from the source package.

| Area | Paths |
| --- | --- |
| Governance | AGENTS.md, README.md, ROADMAP.md, ARCHITECTURE.md, CHANGELOG.md, CONTRIBUTING.md, SECURITY.md, NOTICE, LICENSE |
| Dependency inputs | pyproject.toml, uv.lock, .python-version, third_party/pins.toml |
| Source and scripts | src/cycles_studio/__init__.py, scripts/setup.py, scripts/check.sh, scripts/upstream_tests.py, scripts/guard.py |
| Protection | .gitignore, .github/workflows/checks.yml |
| Tests | tests/unit/test_guard.py, tests/unit/test_setup.py, tests/integration/test_runtime.py, __init__.py in each of these test directories |
| Reserved folders | .gitkeep in assets, benchmarks, tests/regression and tests/stress |
| Documentation | docs/research/FEASIBILITY.md, docs/research/UPSTREAM_ANALYSIS.md, docs/hardware/MODEL_CYCLES.md, docs/limitations/EMULATION_LIMITATIONS.md, docs/development/SETUP.md, docs/development/JOURNAL.md, docs/development/SESSION.md |

## Executed commands and recovery log

The following are the consequential commands, grouped by purpose. The
temporary directory for this session was /tmp/cycles.KIAc53. Browser downloads
of official archives and wheels enabled offline recovery. The [setup guide](SETUP.md)
lists all exact filenames, links, hashes or hash sources and fresh-run commands.

```sh
pwd
ls -la
git status --short --branch
git remote -v
git init --initial-branch=main
cat /etc/os-release
uname -m
python3 --version
uv --version
gcc --version
cmake --version
git ls-remote https://github.com/elekloader/digiemu.git HEAD
git ls-remote https://github.com/unicorn-engine/unicorn.git refs/tags/2.1.4
uv python list --only-installed
UV_CACHE_DIR=/tmp/cycles-uv uv python list --only-installed
UV_CACHE_DIR=/tmp/cycles-uv UV_PYTHON_INSTALL_DIR=/tmp/cycles.KIAc53/python uv python install 3.12.14 --no-bin
python3 -m pytest --version
bwrap --unshare-all --ro-bind /usr /usr --symlink usr/lib lib --symlink usr/lib64 lib64 --dev /dev /usr/bin/true
```

| Failure | Diagnostic and remediation |
| --- | --- |
| Git status and remote | `fatal: not a git repository (or any of the parent directories): .git`. The workspace exposes an empty protected metadata directory. |
| Git initialization | `/home/staticsploit/Desktop/cycles-studio/.git/hooks/: Read-only file system`. Initialize in a writable source copy. Do not replace protected metadata. |
| Both ls-remote calls | `Could not resolve host: github.com`. Use the checked archives or a network-enabled build host. |
| Default uv cache | `Could not acquire lock` then `Read-only file system (os error 30)`. Redirect cache and managed Python into a writable private directory. |
| uv Python download | `Failed to install cpython-3.12.14-linux-x86_64-gnu` then `failed to lookup address information: Temporary failure in name resolution`. Recovered with Astral's SHA-256 verified release archive. |
| Host pytest | `/usr/bin/python3: No module named pytest`. The suite runs on standard unittest without a pytest dependency. |
| Namespace probe | `bwrap: No permissions to create a new namespace, likely because the kernel does not allow non-privileged user namespaces.` Use a dedicated isolated VM for P02. Never fall back to a physical target. |
| Default guard in this directory | `Guard unavailable: Command '['git', 'rev-parse', '--show-toplevel']' returned non-zero exit status 128.` Use --worktree for this local scan and test index mode in a disposable writable repository. |

### Build and test runs

```sh
sha256sum ~/Downloads/digiemu-0.4.1.zip
unzip -z ~/Downloads/digiemu-0.4.1.zip
unzip -z ~/Downloads/unicorn-2.1.4.zip
tar -xzf ~/Downloads/cpython-3.12.14+20260901-x86_64-unknown-linux-gnu-install_only_stripped.tar.gz -C .cycles
UV_CACHE_DIR="$PWD/.cycles/cache" uv lock --offline --python .cycles/python/bin/python3
python3 scripts/setup.py --offline "$HOME/Downloads" --python "$PWD/.cycles/python/bin/python3"
python3 /tmp/cycles.KIAc53/second/scripts/setup.py --offline "$HOME/Downloads" --python "$PWD/.cycles/python/bin/python3"
bash scripts/check.sh smoke
python3 scripts/upstream_tests.py --offline "$HOME/Downloads"
.cycles/python/bin/python3 -m unittest discover -s tests -v
ruff check scripts tests
ruff format --check scripts tests
python3 scripts/guard.py --worktree
python3 scripts/guard.py
```

The setup runs the tagged installer's patch verification and these native
commands in a temporary directory, with CMAKE_BUILD_PARALLEL_LEVEL=4 and
CFLAGS set to map the temporary build prefix to /usr/src/unicorn.

```sh
cmake -S "$work/src" -B "$work/build" -DCMAKE_BUILD_TYPE=Release -DUNICORN_ARCH=m68k -DUNICORN_BUILD_TESTS=OFF
cmake --build "$work/build" --config Release --target unicorn
```

Early diagnostic runs and resolutions, in order

1. In the extracted source, `env -i PATH=/usr/bin:/bin HOME="$PWD/../home" PYTHONNOUSERSITE=1 bash tools/ci/run-tests.sh /usr/bin/python3`
   failed 46 modules on the bare host, including `ModuleNotFoundError: No module named 'unicorn'`
   and `ModuleNotFoundError: No module named 'capstone'`. The locked worker replaced this attempt.
2. The initial `bash scripts/check.sh tests` failed test_packaging with
   `importlib.metadata.PackageNotFoundError: No package metadata was found for python-rtmidi`.
   The final dedicated tests script supplies only verified license metadata in
   a temporary tree. This old check.sh mode was removed.
3. The first temporary-tree test run failed test_unicorn_compat. The
   installer command `bash tools/install-patched-unicorn.sh --dry-run`
   returned exit status 2 without the local .venv. The runner now passes
   PYTHON explicitly. The full suite then passed with skips.
4. The first two unnormalized library digests differed. strings and cmp
   showed random build paths. After the compiler prefix map, two new builds
   matched and the full upstream suite ran again. No patch changes were needed.

The stock negative control used an independent temporary venv with only
the locked unmodified Unicorn wheel. From the extracted digiemu directory
the command was `/tmp/cycles.KIAc53/stock-wheel/bin/python -m emu.unicorn_compat`.
It reported `Installed Unicorn fails the m68k compatibility check`.
The patched runtime remained unchanged.

## Next gate and licensing

P02 requires an isolated VM and a privately supplied model-cycles_OS1.13.syx.
The [profile](../hardware/MODEL_CYCLES.md) gives its known hash. Validate
cold boot, LCD, virtual inputs, sequencing, nonzero PCM and project persistence
as described in [feasibility](../research/FEASIBILITY.md). USB audio and
USB MIDI are unmodeled. Application features beyond P01 remain deferred.

Studio uses GPL-2.0-or-later. No upstream code or binaries ship in this source
package. Preserve the separate upstream notices, review historical provenance
and provide corresponding source before any combined binary release. No
Elektron rights are granted. No emulator result establishes hardware safety.
