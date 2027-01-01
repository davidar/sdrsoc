#!/bin/sh
# SPDX-License-Identifier: MIT
set -eu
. proof/env.sh
mkdir -p proof/build
out=$(mktemp -d "$PWD/proof/build/ring.XXXXXXXX")
echo "Results in $out"
project "$out" proj ""
export ANTT_CACHE_DIR=$out/cache
cp proof/dispatch/Batch.antt proof/ring/Chain.antt proof/ring/Bytes.antt "$out/proj/src/"
cd "$out/proj"
printf 'pub mod Batch\npub mod Chain\npub mod Bytes\n' > src/Lib.antt
"$ANTT" check $opts src > "$out/check.log" 2>&1 || { tail -24 "$out/check.log"; exit 1; }
"$BIN/antt-core" --kernel proved --allow-native-ext nat $opts --show core.Chain.empty --show core.Chain.extend --show core.Chain.publish --show core.Chain.retire --show core.Chain.scan --show core.Bytes.append "$ANTT_CACHE_DIR" > "$out/kernel.txt"
grep -E '^-- it rests|^passed$' "$out/kernel.txt"
[ "$(grep -c '^-- it rests.*axioms: none' "$out/kernel.txt")" = 6 ]
grep -qx passed "$out/kernel.txt"
