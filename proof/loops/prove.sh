#!/bin/sh
# SPDX-License-Identifier: MIT
# Run from repository root with a linked .bin and sibling .elf.
set -eu
. proof/env.sh
image=${1:?provide the path to the linked firmware .bin}
contracts=${2:-proof/loops/contracts.json}
mkdir -p proof/build
out=$(mktemp -d "$PWD/proof/build/loops.XXXXXXXX")
echo "Results in $out"
export PYTHON=${PYTHON:-$PWD/.venv/bin/python3}
sh proof/progress/stage.sh "$out" > "$out/stage.log" 2>&1 || { tail "$out/stage.log"; exit 1; }
export ANTT_CACHE_DIR=$out/merge/cache
src=$out/merge/proj/src
cp proof/src/Rv32.antt proof/progress/Progress.antt proof/progress/Drain.antt proof/progress/Bus.antt proof/loops/*.antt "$src/"
printf 'pub mod Rv32\npub mod Progress\npub mod Drain\npub mod Bus\n' >> "$src/Lib.antt"
python3 proof/loops/generate.py "$image" "$src" --objdump "${RV:-riscv-none-elf-}objdump" \
    --contracts "$contracts" > "$out/goals"
python3 proof/loops/verify_bytes.py "$image" "$src"
cp "$src/../loops.json" "$out/"
cd "$out/merge/proj"
"$ANTT" check $opts src > "$out/check.log" 2>&1 || {
    grep -A6 '^src/Loop.*:[0-9].*: [A-Z]' "$out/check.log" || tail "$out/check.log"
    exit 1
}
set --
count=0
while read -r goal; do
    echo "Checking $goal"
    set -- "$@" --show "$goal"
    count=$((count+1))
done < "$out/goals"
test "$count" -gt 0
"$BIN/antt-core" --kernel proved --allow-native-ext nat $opts "$@" "$ANTT_CACHE_DIR" > "$out/kernel.txt"
grep -E '^-- it rests|^passed$' "$out/kernel.txt"
test "$(grep -c '^-- it rests.*axioms: none' "$out/kernel.txt")" = "$count"
grep -qx passed "$out/kernel.txt"
