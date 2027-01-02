#!/usr/bin/env bash
# Default: local Foundry replays. --fork runs only the read-only proxy rehearsal.
set -euo pipefail
here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
revision=7fb7b4eda6d0718dcad70f0603af5484d144a966
if (( $# )) && ! [[ $1 == --fork && $# -le 2 && ${2:-0} =~ ^[0-9]+$ ]]; then
    echo "Usage: bash $0 [--fork [block-number]]" >&2
    exit 2
fi

# The model needs Python 3.11. The python3 shipped with macOS is older.
python=
for candidate in ${PYTHON:+"$PYTHON"} python3 python3.13 python3.12 python3.11; do
    if "$candidate" -c 'import sys; sys.exit(sys.version_info < (3, 11))' 2>/dev/null; then
        python=$candidate
        break
    fi
done
[[ -n $python ]] || { echo "Python 3.11 or later is required. Set PYTHON to its path." >&2; exit 2; }

work="$(mktemp -d)"
trap 'rm -rf -- "$work"' EXIT
# Materialize only pinned Git objects, including the three Solstice submodules.
if [[ -n "${SOLSTICE_SOURCE:-}" ]]; then
    source_dir="$(cd "$SOLSTICE_SOURCE" && pwd)"
    export FOUNDRY_OFFLINE=true
    git -C "$source_dir" archive "$revision" | tar -xf - -C "$work"
    for dep in lib/forge-std lib/fvm-solidity lib/openzeppelin-contracts; do
        pin="$(git -C "$source_dir" rev-parse "$revision:$dep")"
        git -C "$source_dir/$dep" archive "$pin" | tar -xf - -C "$work/$dep"
    done
else
    git clone --quiet --no-checkout https://github.com/filecoin-project/solstice.git "$work"
    git -C "$work" checkout --quiet --detach "$revision"
    git -C "$work" submodule update --quiet --init --depth 1
fi
cd "$work"
echo "Solstice $revision"
cp "$here/../OpenStreams.sol" src/lib/
git apply "$here/../StreamWeightActor.patch"

if [[ ${1:-} == --fork ]]; then
    rpc=https://api.node.glif.io/rpc/v1
    block=${2:-6679455}
    expected=0x60f4bd147ddb64719855514823bf2111d9f9bb9b3cd0f3bc224074a3fe535a01
    [[ $(cast chain-id --rpc-url "$rpc") == 314 ]] || { echo "Expected Filecoin mainnet" >&2; exit 1; }
    hash="$(cast block --rpc-url "$rpc" "$block" --field hash)"
    if [[ $block == 6679455 && $hash != "$expected" ]]; then
        echo "Unexpected block hash at $block" >&2
        exit 1
    fi
    echo "Read-only Filecoin fork, chain 314, block $block, hash $hash"
    forge script script/Rehearse.s.sol --rpc-url "$rpc" --fork-block-number "$block" --no-storage-caching
    exit
fi

cp "$here/../OpenStreamGate.t.sol" "$here/../EnvelopeVectors.sol" "$here/Settlement.t.sol" "$here/Routing.t.sol" test/
mkdir -p test/registry/test/utils
cp -R "$here/../registry/src" test/registry/
cp "$here/../registry/test/utils/FoundryTest.sol" test/registry/test/utils/
MOCK_PERIODS="$(PYTHONPATH="$here/../.." "$python" -B "$here/activity.py")"
MOCK_ROUTES="$("$python" -B "$here/routing.py" <<< "$MOCK_PERIODS")"
export MOCK_PERIODS MOCK_ROUTES
echo "Mock actors, attribution, calendar, price and pool. Partial Q1 amounts for A, synthetic peers."
# The registry needs via-IR. Keep the upstream build and size checks on their own profile.
tests=(test_SettledPayToHostPromotionAndExhaustion test_FourVaultHandoffs test_CrossRouteGrantCap test_RejectsBadHandoffs)
filter="$(IFS='|'; echo "${tests[*]}")"
forge test --via-ir --match-contract '^(Settlement|Routing)Test$' \
    --match-test "^($filter)\(\)$" --color never -vv | tee result.log
for name in "${tests[@]}"; do
    grep -Fq "[PASS] $name()" result.log
done
