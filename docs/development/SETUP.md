# Linux setup and verification

## Host

Use a clean, user-owned checkout with no firmware. The scripts target GNU/Linux
x86-64. Python 3.11+ runs the bootstrap. The worker requires CPython 3.12.14
with Tk. The reference host has Ubuntu 26.04.1, GCC 15.2, CMake 4.2.3,
Git 2.53.0, Bash, GNU Make, unzip, awk and shasum. uv is pinned to 0.12.10.
Typical Ubuntu/Kubuntu prerequisites and an isolated uv installation are

```sh
sudo apt install build-essential cmake git unzip perl python3 python3-venv ca-certificates libpulse0 libseccomp2
python3 -m venv "$HOME/.local/share/cycles-tools"
"$HOME/.local/share/cycles-tools/bin/python" -m pip install uv==0.12.10 ruff==0.16.10
export PATH="$HOME/.local/share/cycles-tools/bin:$PATH"
python3 scripts/setup.py
bash scripts/check.sh smoke
python3 scripts/upstream_tests.py
```

The package installation and online download paths are provided for fresh
hosts. The reference run used existing tools and offline inputs. No GPU or
audio server is needed for the tests. The upstream desktop uses Tk and
libpulse-simple on Linux. PipeWire needs its PulseAudio compatibility service
for playback. Never route audio to the owner's instrument.

## Offline recipe used here

Keep the following exact files together outside the checkout. Source ZIPs
come from the linked GitHub tags. Their SHA-256 and embedded commit IDs are
in [pins.toml](../../third_party/pins.toml). Pick the indicated wheels from
the package file pages. The scripts verify their hashes against the tagged
digiemu uv.lock before use.

| Input | File |
| --- | --- |
| [digiemu](https://github.com/elekloader/digiemu/archive/refs/tags/v0.4.1.zip) | digiemu-0.4.1.zip |
| [Unicorn](https://github.com/unicorn-engine/unicorn/archive/refs/tags/2.1.4.zip) | unicorn-2.1.4.zip |
| [Unicorn bindings](https://pypi.org/project/unicorn/2.1.4/#files) | unicorn-2.1.4-cp37-abi3-manylinux_2_17_x86_64.manylinux2014_x86_64.whl |
| [Capstone](https://pypi.org/project/capstone/5.0.7/#files) | capstone-5.0.7-py3-none-manylinux_2_17_x86_64.manylinux2014_x86_64.whl |
| [pypcode](https://pypi.org/project/pypcode/4.0.0/#files) | pypcode-4.0.0-cp312-cp312-manylinux_2_27_x86_64.manylinux_2_28_x86_64.whl |
| [Test license metadata only](https://pypi.org/project/python-rtmidi/1.5.8/#files) | python_rtmidi-1.5.8-cp312-cp312-manylinux_2_28_x86_64.whl |

With an existing CPython 3.12.14 pass its absolute path to --python. Otherwise
add [Astral's 20260901 standalone build](https://github.com/astral-sh/python-build-standalone/releases/tag/20260901)
and verify it before extraction. In a fresh checkout run

```sh
set -eu
cache="$HOME/Downloads"
py="$cache/cpython-3.12.14+20260901-x86_64-unknown-linux-gnu-install_only_stripped.tar.gz"
echo "72748da13197c1fb161e3afeef20a6a385ff24f2165e6e2758e47008e7faba4c  $py" | sha256sum -c -
mkdir -m 700 .cycles
tar -xzf "$py" -C .cycles
python3 scripts/setup.py --offline "$cache" --python "$PWD/.cycles/python/bin/python3"
python3 scripts/upstream_tests.py --offline "$cache"
.cycles/python/bin/python3 -m unittest discover -s tests -v
ruff check scripts tests
ruff format --check scripts tests
python3 scripts/guard.py --worktree
```

The installer refuses an existing .cycles/digiemu. Preserve it and use a new
checkout for an independent build. Never run uv sync inside the worker after
patching. It can restore the stock native library. If the semantic probe fails,
rebuild cleanly. If a ZIP hash changes, stop and review the source and commit
before updating any digest. Do not disable verification.

The Studio uv.lock covers the dependency-free tooling. The separate upstream
lock selects three runtime wheels. setup.py adapts the pinned installer in a
temporary file, substituting an already verified source tree for Git cloning
and normalizing build paths. The original installer, six SHA-256 checks,
ordered git apply checks, m68k Release target, atomic replacement and semantic
test remain in use. A temporary test tree gets only the optional distribution's
license and metadata. Neither its Python driver nor native module is installed.

## P02 stock validation

Use an unprivileged account on Linux x86-64 with Landlock ABI 5 or newer,
libseccomp.so.2 and several GiB free in /tmp. The probe is mandatory inside
every validation. It may also be run alone. The reference host uses ABI 8
and libseccomp2 2.6.0-2ubuntu5. No network or physical I/O is required.

```sh
python3 scripts/stock.py --probe
stock="$HOME/Downloads/model-cycles_OS1.13.zip"
python3 scripts/stock.py --firmware "$stock"
# Optional integration test, repeats the entire validation
CYCLES_STOCK="$stock" .cycles/python/bin/python3 -m unittest discover -s tests -v
```

Alternatively supply a local .syx file with the identical 890016-byte payload.
The ZIP reader reads only the single expected firmware member into memory.
There is no extraction to the source directory. Keep inputs private, outside
Git. Any other release is unverified and rejected. The stock test is skipped
when CYCLES_STOCK is absent. Do not set it in CI.

The CLI emits aggregate JSON to stdout. Add `--markdown` for a readable
summary. Exit 0 means the requested mode passed, 1 signals a failed
validation, and 2 indicates a blocked run or invalid arguments. The worker
has a 30-minute wall-clock limit. If isolation fails, check the host kernel,
libseccomp and syscall restrictions. If runtime checks fail, rebuild with
the exact P01 inputs in a fresh directory. For boot or storage failures,
check available scratch space and the stock digest. Never disable safeguards
to work around a failure. See [P02](P02.md) for the precise evidence limits.

## Direct upstream CLI reference

These are upstream commands, outside the P01 smoke test. **Use only inside
a disposable Linux VM with no USB, MIDI, physical audio devices, network,
host sockets or shared writable folders.** Build inside the VM, then disconnect
networking. Supply only a read-only copy of the user's official stock file.
Do not expose the original. The virtual desktop must be local to the VM.
A temporary home alone provides no OS sandbox.

```sh
set -eu
umask 077
cd .cycles/digiemu
unset PYTHONPATH PYTHONHOME UNICORN_LIB_PATH
export PYTHONNOUSERSITE=1
py="$PWD/.venv/bin/python"
stock=/mnt/stock/model-cycles_OS1.13.syx
echo "44fe586269631a0ca7da25a3383fc6733c314809505fc3cc52f1e0ed9800640c  $stock" | sha256sum -c -
session=$(mktemp -d)
"$py" -m emu.unicorn_compat
"$py" -c 'import importlib.util as u; assert u.find_spec("rtmidi") is None'
"$py" -m emu.portable --home "$session" --add "$stock"
"$py" -m emu.portable --home "$session" --list
"$py" -m emu.portable --home "$session"
```

Select Play in the upstream launcher. Keep the VM session private. Unknown
hashes must stop the sequence. Do not use --yes, --reset or physical I/O.
For a separate P02 stock-against-stock control in that VM, with the same
variables, the validation entry point is

```sh
"$py" -m emu.fwcheck "$stock" --baseline "$stock" --out "$session/control"
```

Review warnings as well as exit codes. The report and any comparison frames
are private. No command in this section was run with firmware during P01.
