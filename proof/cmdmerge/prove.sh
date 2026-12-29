#!/bin/sh
# SPDX-License-Identifier: MIT
# Elaborate CmdMerge from gateware/sdrsoc/soc.py, synthesize to BTOR2 with Yosys,
# prove every hardware fact with CaDiCaL LRAT certificates, and check Spec + Props + Refine
# in AnTT and with the proved kernel (axioms: none).
# Usage: RATTLE=~/git/rattle YOSYS=... CADICAL=... PYTHON=.venv/bin/python3 sh proof/cmdmerge/prove.sh OUT
set -eu
here=$(cd "$(dirname "$0")" && pwd)
root=$(cd "$here/.." && pwd)
. "$root/env.sh"
mkdir -p "$1"; out=$(cd "$1" && pwd)
rm -rf "${out:?}/cache" "${out:?}/proj" "${out:?}/net" "${out:?}/proved.txt"
PY=${PYTHON:-$root/../.venv/bin/python3}

export ANTT_CACHE_DIR=$out/cache; mkdir -p "$out/cache" "$out/net"
project "$out" proj ", \"sat\": \"$L/sat\""
for m in Base Cond Cut Sim Shift Mean; do cp "$root/src/$m.antt" "$out/proj/src/"; done
cp "$here"/src/*.antt "$out/proj/src/"

echo "== elaborate"
"$PY" -c "
from amaranth.back import verilog
from sdrsoc.soc import CmdMerge
from sdrsoc.sim.fwradio import FIRMWARE_RADIO
c = CmdMerge(FIRMWARE_RADIO, tag=True)
ports = [c.host_cmd, c.host_stb, c.cpu_cmd, c.cpu_rdy, c.cpu_take, c.out, c.out_stb, c.out_cpu, c.host_ready, c.host_lost, c.level]
open('$out/net/cmdmerge.v', 'w').write(verilog.convert(c, name='cmdmerge', ports=ports, emit_src=False))
"

echo "== netlist"
"${YOSYS:-yosys}" -q -e 'multiple conflicting drivers' -l "$out/net/y.log" -p \
  "read_verilog $out/net/cmdmerge.v; hierarchy -top cmdmerge; proc -norom; flatten; check; setundef -anyseq; opt -full -nodffe -nosdff; opt_clean -purge; memory_collect; memory_map; opt -full -nodffe -nosdff; opt_clean -purge; async2sync; dffunmap; opt -fast -nodffe -nosdff; dffunmap; opt_clean -purge; tee -o $out/net/stat.txt stat; write_btor -s $out/net/net.btor; write_verilog -noattr $out/net/net.v"

echo "== certificates"
python3 "$here/prove.py" "$out/net/net.btor" "$out/proj"

cd "$out/proj"
{
  for m in Base Cond Cut Sim Shift Mean Spec Props Net Clauses; do echo "pub mod $m"; done
  for g in src/G_*.antt; do echo "pub mod $(basename "$g" .antt)"; done
  for m in Steps Regs Refine; do echo "pub mod $m"; done
} > src/Lib.antt

echo "== check goals"
ls src/G_*.antt | xargs -P "${JOBS:-8}" -n 1 "$ANTT" check $opts > "$out/goals.txt" 2>&1 || { grep -v 'admitted\|: note' "$out/goals.txt" | head -30; exit 1; }

echo "== check spec, props, refine"
"$ANTT" check $opts src

if [ "${CORE:-1}" != 0 ]; then
  T="Refine.starts Refine.implements Refine.hw-cpu-masked Refine.hw-quiet-after-exclusive Refine.hw-no-loss Props.cpu-masked Props.host-intact Props.host-priority Props.idle-zero-latency Props.quiet-after-exclusive Props.order-and-conservation Props.no-loss-under-backpressure"
  shows=; for t in $T; do shows="$shows --show core.$t"; done
  echo "== kernel"
  "$BIN/antt-core" --kernel proved --allow-native-ext nat $opts $shows "$out/cache" > "$out/kernel.txt" || { tail -10 "$out/kernel.txt"; exit 1; }
  grep -E '^-- it rests|^passed$' "$out/kernel.txt"
  [ "$(grep -c '^-- it rests.*axioms: none' "$out/kernel.txt")" = "$(echo $T | wc -w)" ] && grep -qx passed "$out/kernel.txt" || { echo "axiom or missing theorem" >&2; exit 1; }
  echo "cmdmerge $(sha256sum "$out/net/cmdmerge.v" | cut -d' ' -f1): $T" > "$out/proved.txt"
  cat "$out/proved.txt"
fi
