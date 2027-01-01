#!/bin/sh
# SPDX-License-Identifier: MIT
set -eu
. proof/env.sh
image=${1:?provide firmware binary and sibling ELF}
mkdir -p proof/build
out=$(mktemp -d "$PWD/proof/build/flow.XXXXXXXX")
echo "Results in $out"
shift
analysis=bounds
if [ "${1:-}" = --loops ]; then
    analysis=charges
    shift
fi
python3 "proof/flow/$analysis.py" "$image" "$out/bounds.json"
project "$out" proj ""
export ANTT_CACHE_DIR=$out/cache
cp proof/src/Base.antt proof/src/Rv32.antt proof/flow/Cert.antt proof/flow/Rank.antt proof/flow/Isa.antt proof/dispatch/Batch.antt proof/flow/Spend.antt "$out/proj/src/"
python3 proof/flow/emit.py "$image" "$out/bounds.json" "$out/proj/src/Linked.antt" "$@"
printf 'pub mod Base\npub mod Rv32\npub mod Rank\npub mod Cert\npub mod Isa\npub mod Linked\npub mod Batch\npub mod Spend\n' > "$out/proj/src/Lib.antt"
cd "$out/proj"
"$ANTT" check $opts src > "$out/check.log" 2>&1 || { tail -30 "$out/check.log"; exit 1; }
"$BIN/antt-core" --kernel proved --allow-native-ext nat $opts --show core.Linked.returns --show core.Spend.leave "$ANTT_CACHE_DIR" > "$out/kernel.txt"
grep -E '^-- it rests|^passed$' "$out/kernel.txt"
[ "$(grep -c '^-- it rests.*axioms: none' "$out/kernel.txt")" = 2 ]
grep -qx passed "$out/kernel.txt"
