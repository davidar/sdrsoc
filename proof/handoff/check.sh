#!/bin/sh
set -eu
cd "$(dirname "$0")/../.."
. proof/env.sh
out=$PWD/proof/build/handoff
mkdir -p "$out"
RV=${RV:-riscv-none-elf-}
fw=$out/fw
mkdir -p "$fw/rv32-ot/obj"
make -s -C firmware OUT="$fw" PYTHON=python3 "$fw/rv32-ot/include/syscfg/syscfg.h"
make -s -C firmware OUT="$fw" PYTHON="${PYTHON:-$PWD/.venv/bin/python}" T=rv32-ot RFCAT=1 RV="$RV" \
    RVFLAGS='-march=rv32imc_zicsr -mabi=ilp32 -Os -ffunction-sections -fdata-sections' "$fw/rv32-ot/obj/radio.o"
"${RV}ld" -m elf32lriscv --no-relax --unresolved-symbols=ignore-all -T proof/handoff/claim.ld -o "$out/claim.elf" "$fw/rv32-ot/obj/radio.o"
"${RV}nm" "$out/claim.elf" > "$out/symbols"
grep -Eq '^00001000 . ext_owner$' "$out/symbols"
grep -Eq '^00000000 . tx_try_claim$' "$out/symbols"
"${RV}objcopy" -j .claim -O binary "$out/claim.elf" "$out/claim.bin"
"${RV}objdump" -dj.claim "$out/claim.elf" > "$out/claim.asm"
project "$out" proj ""
cp proof/src/Base.antt proof/src/Rv32.antt proof/handoff/Decision.antt "$out/proj/src/"
cd "$out/proj"
printf 'pub mod Base\npub mod Rv32\npub mod Image\npub mod Decision\n' > src/Lib.antt
python3 - <<'PY'
from pathlib import Path
from struct import unpack
binary = Path('../claim.bin').read_bytes()
words = unpack('<48H', binary[:96])
v = '0'
for i, w in reversed(list(enumerate(words))):
    v = f'cond (eqb i {i}) {w} ({v})'
Path('src/Image.antt').write_text(f'''from Prim.Native.Nat use ℕ
from native.Bool use eqb
from std.Bool use cond
unfoldable pub code : ℕ → ℕ
code i = {v}
''')
PY
export ANTT_CACHE_DIR=$(mktemp -d "$out/cache.XXXXXX")
"$ANTT" check $opts src > "$out/check.log" 2>&1 || { head -12 "$out/check.log"; exit 1; }
"$BIN/antt-core" --kernel proved --allow-native-ext nat $opts --show core.Decision.released --show core.Decision.retained "$ANTT_CACHE_DIR" > "$out/kernel.txt"
grep -E '^-- it rests|^passed$' "$out/kernel.txt"
test "$(grep -c '^-- it rests.*axioms: none' "$out/kernel.txt")" = 2
grep -qx passed "$out/kernel.txt"
