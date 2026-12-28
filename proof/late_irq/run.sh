#!/bin/sh
# SPDX-License-Identifier: MIT
# Late interrupts, counted (late_irq.cpp): sh run.sh CORE OUT [programs] [seed] [external 0|1]
#   CORE: a name in ../../cores/manifest.json, or a file VexRiscv_NAME.v in the form cores.py gives it
#   external: raise the external line too, through the interrupt array's own mask CSR (stock and s2_slow only)
set -e
here=$(cd "$(dirname "$0")" && pwd); mkdir -p "$2"
case $1 in *.v) v=$1;; *) v=$(python3 "$here/../../cores/cores.py" path "$1");; esac; top=$(basename "$v" .v)
[ -x "$2/o/Vcore" ] || "${VERILATOR:-verilator}" --cc --exe --build -j 4 -O3 -Wno-fatal -Wno-lint -Wno-style --x-initial 0 --x-assign 0 --prefix Vcore --top-module "$top" -CFLAGS -O2 -Mdir "$2/o" "$v" "$here/late_irq.cpp" > "$2/build.log" 2>&1 || { tail -20 "$2/build.log"; exit 1; }
python3 "$here/late_irq.py" "${3:-100}" "${4:-1}" "${5:-0}" > "$2/p.txt"; "$2/o/Vcore" "$2/p.txt"
