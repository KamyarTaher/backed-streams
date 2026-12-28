#!/usr/bin/env bash
# Proves every theorem in this folder and shows that each proof notices a broken version of the code.
# Exits with 0 only if all of them go through. Needs Python 3.11 or newer and Foundry.
#
#   bash proofs/run_proofs.sh            the whole suite, about 160 s of CPU time
#   bash proofs/run_proofs.sh T4 T13     only these theorems
#   bash proofs/run_proofs.sh --write    the whole suite, then RESULTS.md
#
# PYTHON=... picks the interpreter, JOBS=... the number of processes.
set -euo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
sim="$(dirname "$here")"
export PYTHONDONTWRITEBYTECODE=1

command -v forge >/dev/null || { echo "Foundry is needed: https://getfoundry.sh" >&2; exit 1; }

usable() { [ -x "$(command -v "$1" 2>/dev/null)" ] && "$1" -c 'import sys, z3; sys.exit(sys.version_info < (3, 11))' 2>/dev/null; }

python=""
for candidate in "${PYTHON:-}" "${VIRTUAL_ENV:+$VIRTUAL_ENV/bin/python}" "$sim/.venv/bin/python" "$sim/../.venv/bin/python" python3; do
    if [ -n "$candidate" ] && usable "$candidate"; then
        python="$candidate"
        break
    fi
done
if [ -z "$python" ]; then
    # No Python here has the solver. Install the pinned one in a temporary environment.
    work="$(mktemp -d)"
    trap 'rm -rf -- "$work"' EXIT
    "${PYTHON:-python3}" -m venv "$work/venv"
    "$work/venv/bin/python" -m pip install --quiet --disable-pip-version-check -r "$here/requirements.txt"
    python="$work/venv/bin/python"
    usable "$python" || { echo "Python 3.11 or newer is needed" >&2; exit 1; }
fi

cd "$sim"
"$python" -m proofs "$@"
