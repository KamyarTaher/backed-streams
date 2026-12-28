#!/usr/bin/env bash
# Local replay: SOLSTICE_SOURCE=/path/to/initialized/solstice bash solidity/run.sh
# The source checkout may be dirty. Only the pinned Git objects are used.
set -euo pipefail

export FOUNDRY_PROFILE=ci FOUNDRY_FUZZ_RUNS=256 FOUNDRY_INVARIANT_RUNS=256 FOUNDRY_INVARIANT_DEPTH=500
commit=7fb7b4eda6d0718dcad70f0603af5484d144a966
here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# CI regenerates the results in its Python job. Also reject local tracked
# table drift when this package is itself a Git checkout.
if git -C "$here/.." rev-parse --is-inside-work-tree >/dev/null 2>&1; then
    git -C "$here/.." diff --exit-code -- 'results/*.csv' 'results/*.json' 'results/*.md'
fi
work="$(mktemp -d)"
trap 'rm -rf -- "$work"' EXIT
if [[ -n "${SOLSTICE_SOURCE:-}" ]]; then
    source_dir="$(cd "$SOLSTICE_SOURCE" && pwd)"
    export FOUNDRY_OFFLINE=true GIT_ALLOW_PROTOCOL=file
    git clone --quiet --no-hardlinks --no-checkout "$source_dir" "$work/solstice"
else
    git clone --quiet --no-checkout https://github.com/filecoin-project/solstice.git "$work/solstice"
fi
cd "$work/solstice"
git checkout --quiet --detach "$commit"
if [[ -n "${source_dir:-}" ]]; then
    for dep in lib/forge-std lib/fvm-solidity lib/openzeppelin-contracts; do
        git clone --quiet --no-hardlinks --no-checkout "$source_dir/$dep" "$dep"
        git -C "$dep" checkout --quiet --detach "$(git rev-parse "HEAD:$dep")"
    done
else
    git submodule update --quiet --init --depth 1
fi

echo "Solstice $(git rev-parse HEAD)"
forge --version
forge config --json | python3 -c '
import json, sys
c = json.load(sys.stdin)
counts = c["fuzz"]["runs"], c["invariant"]["runs"], c["invariant"]["depth"]
print("CI fuzz runs, invariant runs, invariant depth", counts)
if counts != (256, 256, 500):
    sys.exit("Unexpected Foundry profile")
'

echo "== pinned upstream gate"
cp "$here/LiveGate.t.sol" test/
forge test --match-path test/LiveGate.t.sol

echo "== patched SWA and upstream tests"
cp "$here/OpenStreams.sol" src/lib/
cp "$here/OpenStreamGate.t.sol" "$here/OpenStreamHalmos.t.sol" "$here/EnvelopeVectors.sol" test/
git apply "$here/StreamWeightActor.patch"
forge test "$@"

git cat-file -e 7fb7b4e:storage-layout/layout.json
python3 tools/storage_layout.py --check
python3 tools/storage_layout.py --compat 7fb7b4e
# Size deployable sources in isolation. A populated test cache includes oversized upstream mocks.
forge build --sizes --force src/

if command -v halmos >/dev/null; then
    # Halmos needs ASTs for every artifact and the solver installed with its wheel.
    forge clean
    halmos --version
    halmos --contract OpenStreamHalmos --solver-command yices-smt2 --solver-threads 2 --solver-timeout-assertion 30s
elif [[ "${REQUIRE_HALMOS:-0}" == 1 ]]; then
    echo "Install halmos==0.3.3 for the symbolic checks" >&2
    exit 1
else
    echo "Halmos unavailable. Foundry fuzzing only, symbolic checks skipped." >&2
fi
