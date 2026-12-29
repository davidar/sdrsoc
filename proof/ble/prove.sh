#!/bin/sh
# SPDX-License-Identifier: MIT
# End-to-end BLE Link Layer CSA #1 formal verification pipeline:
#   1. Compile real Apache NimBLE (`ble_ll_conn_calc_dci` + `ble_ll_utils_chan_map_remap`)
#      for RV32IMC (-Os) from firmware/ext/nimble — both HEAD (fixed) and pre-b06c4d3a (buggy).
#   2. Automatically discover the real upstream NimBLE `curchan == 37` channel-selection
#      violation as a concrete SAT counterexample via CaDiCaL (`verify_csa1.py`), and confirm
#      UNSAT on the fixed binary across all ~6.1e13 inputs.
#   3. Extract the compiled RV32IMC machine code of `csa1_fixed.bin` into `Csa1Code.antt`
#      + 73 machine-checked single-instruction lemmas (`Csa1Steps.antt`) on `proof/src/Rv32.antt`.
#   4. Typecheck `Ble.antt` (Bluetooth Core Spec v5.4 Vol 6 Part B/C) and `Csa1Proof.antt`
#      in AnTT, and independently recheck all theorems in `antt-core --kernel proved`
#      with zero axioms (`axioms: none`).
#
# Usage:
#   RATTLE=~/git/rattle RV=~/tools/xpack-riscv-none-elf-gcc-14.2.0-3/bin/riscv-none-elf- \
#   CADICAL=~/tools/cadical/cadical sh proof/ble/prove.sh proof/build/ble-run
set -eu
here=$(cd "$(dirname "$0")" && pwd)
root=$(cd "$here/.." && pwd)
repo=$(cd "$root/.." && pwd)
. "$root/env.sh"

mkdir -p "$1"; out=$(cd "$1" && pwd)
rm -rf "${out:?}/fw" "${out:?}/cache" "${out:?}/proj" "${out:?}/proved.txt"
mkdir -p "$out/fw/include/syscfg" "$out/cache"

RV=${RV:-riscv-none-elf-}
FW="$repo/firmware"
NIMBLE="$FW/ext/nimble"
DRV="$FW/ble/driver"
NPL="$FW/npl/bare"
TRN="$FW/ble/transport"

echo "== 1. compile RV32IMC NimBLE CSA #1 (fixed HEAD + buggy pre-b06c4d3a)"
python3 -I "$FW/tools/nimble_syscfg.py" "$NIMBLE" "$FW/cfg/syscfg.yml" \
  "$out/fw/include/syscfg/syscfg.h" "$DRV/syscfg.yml" "$TRN/syscfg.yml" > "$out/fw/syscfg.txt"

cat > "$out/fw/stub.c" <<'EOF'
void __assert_func(const char *f, int l, const char *fn, const char *e) { for (;;) {} }
EOF

cat > "$out/fw/csa1.ld" <<'EOF'
ENTRY(ble_ll_conn_calc_dci)
SECTIONS {
  . = 0x0;
  .text : { *(.text.ble_ll_conn_calc_dci) *(.text.ble_ll_utils_chan_map_remap) *(.text*) }
  .rodata : { *(.rodata*) }
  /DISCARD/ : { *(.comment .riscv.attributes .eh_frame) }
}
EOF

# Reproduce the real upstream Apache NimBLE bug (fixed in commit b06c4d3a: `>` -> `>=`).
python3 -c '
from pathlib import Path
src = Path("'"$NIMBLE"'/nimble/controller/src/ble_ll_conn.c").read_text()
old = "if (curchan >= BLE_PHY_NUM_DATA_CHANS)"
new = "if (curchan > BLE_PHY_NUM_DATA_CHANS)"
assert src.count(old) == 1, f"expected 1 occurrence of {old!r}"
Path("'"$out"'/fw/ble_ll_conn_buggy.c").write_text(src.replace(old, new, 1))
'

CFLAGS="-march=rv32imc_zicsr -mabi=ilp32 -Os -ffunction-sections -fdata-sections -DNIMBLE_CFG_CONTROLLER=1 -std=gnu11 -Wall -Wno-unused-function -Wno-unused-variable -Wno-unused-but-set-variable -Wno-address-of-packed-member"
INC="-I$FW/include -I$DRV/include -I$NPL/include -I$DRV/src -I$out/fw/include -I$NIMBLE/nimble/include -I$NIMBLE/nimble/controller/include -I$NIMBLE/nimble/controller/src -I$NIMBLE/nimble/transport/include -I$NIMBLE/nimble/transport/common/hci_h4/include -I$NIMBLE/porting/nimble/include"

"${RV}gcc" $CFLAGS $INC -c "$NIMBLE/nimble/controller/src/ble_ll_conn.c" -o "$out/fw/conn_fixed.o"
"${RV}gcc" $CFLAGS $INC -c "$out/fw/ble_ll_conn_buggy.c" -o "$out/fw/conn_buggy.o"
"${RV}gcc" $CFLAGS $INC -c "$NIMBLE/nimble/controller/src/ble_ll_utils.c" -o "$out/fw/utils.o"
"${RV}gcc" $CFLAGS -c "$out/fw/stub.c" -o "$out/fw/stub.o"

for tag in fixed buggy; do
  "${RV}ld" -T "$out/fw/csa1.ld" --gc-sections -o "$out/fw/csa1_${tag}.elf" \
    "$out/fw/conn_${tag}.o" "$out/fw/utils.o" "$out/fw/stub.o"
  "${RV}objcopy" -O binary "$out/fw/csa1_${tag}.elf" "$out/fw/csa1_${tag}.bin"
done
sha256sum "$out/fw/csa1_fixed.bin" "$out/fw/csa1_buggy.bin"

echo "== 2. SAT bug-finder on unpatched NimBLE (expect counterexample) & UNSAT on fixed"
CAD=${CADICAL:-cadical}
if CADICAL="$CAD" python3 "$here/verify_csa1.py" "$out/fw/csa1_buggy.bin" --mode channel; then
  echo "ERROR: expected SAT counterexample on csa1_buggy.bin!" >&2
  exit 1
fi
CADICAL="$CAD" python3 "$here/verify_csa1.py" "$out/fw/csa1_fixed.bin" --mode both

echo "== 3. extract RV32IMC machine code & generate per-PC Rv32.step lemmas"
export ANTT_CACHE_DIR=$out/cache
project "$out" proj ""
for m in Base Cond Rv32; do cp "$root/src/$m.antt" "$out/proj/src/"; done
for m in Ble Rv32Run Csa1Proof; do cp "$here/src/$m.antt" "$out/proj/src/"; done
python3 "$here/mkcode.py" "$out/fw/csa1_fixed.bin" "$out/proj/src"

cat > "$out/proj/src/Lib.antt" <<'EOF'
pub mod Base
pub mod Cond
pub mod Rv32
pub mod Ble
pub mod Rv32Run
pub mod Csa1Code
pub mod Csa1Steps
pub mod Csa1Proof
EOF

echo "== 4. check Ble, Rv32Run, Csa1Code, Csa1Steps, Csa1Proof in AnTT"
cd "$out/proj"
"$ANTT" check $opts src

if [ "${CORE:-1}" != 0 ]; then
  T="Csa1Proof.csa1-binary-adheres-to-ble-spec Csa1Proof.remap-call Ble.csa2-sample1-ev0 Ble.csa2-sample1-ev1 Ble.csa2-sample1-ev2 Ble.csa2-sample1-ev3 Ble.csa2-sample2-ev6 Ble.csa2-sample2-ev7 Ble.csa2-sample2-ev8 Ble.csa1-check-37-used0 Ble.csa1-check-37-unused0"
  shows=; for t in $T; do shows="$shows --show core.$t"; done
  echo "== 5. antt-core proved kernel recheck (axioms: none)"
  "$BIN/antt-core" --kernel proved --allow-native-ext nat $opts $shows "$out/cache" > "$out/kernel.txt" || { tail -20 "$out/kernel.txt"; exit 1; }
  grep -E '^-- it rests|^passed$' "$out/kernel.txt"
  [ "$(grep -c '^-- it rests.*axioms: none' "$out/kernel.txt")" = "$(echo $T | wc -w)" ] && grep -qx passed "$out/kernel.txt" || { echo "axiom or missing theorem" >&2; exit 1; }
  echo "ble-csa1 $(sha256sum "$out/fw/csa1_fixed.bin" | cut -d' ' -f1): $T" > "$out/proved.txt"
  cat "$out/proved.txt"
fi
