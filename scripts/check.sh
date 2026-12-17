#!/usr/bin/env bash
# Run only fixed, firmware-free entry points. Do not forward arbitrary arguments.
set -euo pipefail
umask 077
root=$(cd "$(dirname "$0")/.." && pwd)
cd "$root/.cycles/digiemu" || exit 1
python=$PWD/.venv/bin/python
[[ -x $python ]] || { echo 'Missing runtime. Run scripts/setup.py first.' >&2; exit 1; }
[[ $# -eq 1 && $1 == smoke ]] || exit 2
tmp=$(mktemp -d /tmp/cycles-check.XXXXXXXX)
trap 'rm -rf -- "$tmp"' EXIT
clean=(env -i "HOME=$tmp" "TMPDIR=$tmp" PATH=/usr/bin:/bin LANG=C.UTF-8
       "GIT_CEILING_DIRECTORIES=$root/.cycles" PYTHONNOUSERSITE=1)
"${clean[@]}" "$python" -c '
import importlib.util, importlib.metadata, platform
assert platform.python_version() == "3.12.14"
assert importlib.util.find_spec("rtmidi") is None, "Unexpected MIDI binding"
for name, version in [("unicorn","2.1.4"),("capstone","5.0.7"),("pypcode","4.0.0")]:
    assert importlib.metadata.version(name) == version, name
'
"${clean[@]}" "$python" -m emu.unicorn_compat
"${clean[@]}" "$python" -m emu.portable --home "$tmp/empty" --list
