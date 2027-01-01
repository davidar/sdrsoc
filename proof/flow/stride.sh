#!/bin/sh
# SPDX-License-Identifier: MIT
set -eu
. proof/env.sh
mkdir -p proof/build
out=$(mktemp -d "$PWD/proof/build/stride.XXXXXXXX")
echo "Results in $out"
project "$out" proj ""
export ANTT_CACHE_DIR=$out/cache
cp proof/src/Base.antt proof/src/Rv32.antt proof/dispatch/Batch.antt proof/flow/Stride.antt "$out/proj/src/"
python3 proof/flow/stride.py "$1" "$out" > "$out/modules"
cd "$out/proj"
printf 'pub mod Base\npub mod Rv32\npub mod Batch\npub mod Stride\n' > src/Lib.antt
set --
while read -r name; do
  echo "pub mod $name" >> src/Lib.antt
  set -- "$@" --show "core.$name.exits"
done < "$out/modules"
"$ANTT" check $opts src > "$out/check.log" 2>&1 || { grep -m 6 -A2 '^src/.*:[0-9]' "$out/check.log" | cut -c1-200; exit 1; }
"$BIN/antt-core" --kernel proved --allow-native-ext nat $opts "$@" "$ANTT_CACHE_DIR" > "$out/kernel.txt"
grep -E '^-- it rests|^passed$' "$out/kernel.txt"
[ "$(grep -c '^-- it rests.*axioms: none' "$out/kernel.txt")" = "$(wc -l < "$out/modules")" ]
grep -qx passed "$out/kernel.txt"
