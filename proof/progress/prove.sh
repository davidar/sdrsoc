#!/bin/sh
# SPDX-License-Identifier: MIT
# From the repo root, with RATTLE, PYTHON and RV as in the README.
set -eu
root=$(cd "$(dirname "$0")/../.." && pwd)
cd "$root"
. proof/env.sh
mkdir -p proof/build
out=$(mktemp -d "$root/proof/build/progress.XXXXXXXX")
echo "Results in $out"
export PYTHON=${PYTHON:-$root/.venv/bin/python3}
RV=${RV:-riscv-none-elf-}
fw=$out/fw
mkdir -p "$fw/rv32-ot/obj"
make -s -C firmware OUT="$fw" PYTHON=python3 "$fw/rv32-ot/include/syscfg/syscfg.h"
make -s -C firmware OUT="$fw" PYTHON="$PYTHON" T=rv32-ot RFCAT=1 RV="$RV" \
    RVFLAGS='-march=rv32imc_zicsr -mabi=ilp32 -Os -ffunction-sections -fdata-sections' "$fw/rv32-ot/obj/radio.o"
echo 'SECTIONS { .text 0 : { KEEP(*(.text.cmd)) } /DISCARD/ : { *(*) } }' > "$fw/cmd.ld"
"${RV}ld" -m elf32lriscv -T "$fw/cmd.ld" -o "$fw/cmd.elf" "$fw/rv32-ot/obj/radio.o"
"${RV}objcopy" -O binary "$fw/cmd.elf" "$fw/cmd.bin"
"${RV}objdump" -d "$fw/cmd.elf" > "$fw/cmd.asm"

sh proof/progress/stage.sh "$out"
export ANTT_CACHE_DIR=$out/merge/cache
src=$out/merge/proj/src
cp proof/src/Rv32.antt proof/progress/*.antt "$src/"
python3 - "$fw/cmd.bin" "$src/Poll.antt" <<'PY'
from pathlib import Path
import struct, sys
binary, source = map(Path, sys.argv[1:])
words = struct.unpack('<9H', binary.read_bytes())
body = '0'
for i, word in reversed(list(enumerate(words))):
    body = f'cond (eqb i {i}) {word} ({body})'
literal = source.read_text().split('code i = ', 1)[1].split('\n\n', 1)[0]
if ''.join(body.replace('(0)', '0').split()) != ''.join(literal.split()):
    sys.exit('cmd bytes changed: compare cmd.asm with Poll.code')
PY
printf 'pub mod Rv32\npub mod Progress\npub mod Drain\npub mod Bus\npub mod Poll\n' >> "$src/Lib.antt"
cd "$out/merge/proj"
"$ANTT" check $opts src > "$out/check.log" 2>&1 || { tail -20 "$out/check.log"; exit 1; }
"$BIN/antt-core" --kernel proved --allow-native-ext nat $opts \
  --show core.Bus.write --show core.Bus.command --show core.Bus.dispatch --show core.Drain.word-service --show core.Progress.chain --show core.Drain.hw-service --show core.Drain.hw-wait-bound --show core.Drain.room --show core.Poll.cmd-progress \
  "$ANTT_CACHE_DIR" > "$out/kernel.txt"
grep -E '^-- it rests|^passed$' "$out/kernel.txt"
test "$(grep -c '^-- it rests.*axioms: none' "$out/kernel.txt")" = 9
grep -qx passed "$out/kernel.txt"
sha256sum "$fw/cmd.bin" "$out/merge/net/cmdmerge.v" > "$out/proved.txt"
