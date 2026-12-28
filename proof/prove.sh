#!/bin/sh
# SPDX-License-Identifier: MIT
# From the core's Verilog to the checked theorems of src/Theorem.antt: sh prove.sh OUT [CORE.v]
#   CORE.v    default: min_strict's text as its generator wrote it, from cores.py, which generates it if need be. Any other file must be a core of ../cores/manifest.json too: this refuses one
#             that is not, so that a theorem never is about a netlist nobody can place
#   CORE=0    leave out the recheck by the proved kernel
#   JOBS=n    certificates checked at a time, up to 3 GB each (default 4)
# Seconds and memory of each step: OUT/times.txt. What was proved, about which file: OUT/proved.txt, written at the end only.
set -eu
here=$(cd "$(dirname "$0")" && pwd); . "$here/env.sh"; mkdir -p "$1"; out=$(cd "$1" && pwd)
rm -rf "${out:?}/cache" "${out:?}/proj" "${out:?}/net" "${out:?}/proved.txt"; : > "$out/times.txt"
if [ $# -gt 1 ]; then cp "$2" "$out/core.v"; else python3 "$here/../cores/cores.py" raw min_strict > "$out/core.v"; fi
name=$(python3 "$here/../cores/cores.py" known "$out/core.v") || { echo "refused" >&2; exit 3; }
sum=$(sha256sum "$out/core.v" | cut -d' ' -f1); echo "core $name, sha256 $sum"

export ANTT_CACHE_DIR=$out/cache; mkdir -p "$out/cache"; project "$out" proj ", \"sat\": \"$L/sat\""; cp "$here"/src/*.antt "$out/proj/src/"
if /usr/bin/time -f x true 2> /dev/null; then timed() { /usr/bin/time -a -o "$out/times.txt" -f "$@"; }; else timed() { shift; "$@"; }; fi
step() { n=$1; shift; echo "== $n"; timed "$n: %e s wall, %U s cpu, %M KB" "$@"; }
step netlist sh "$here/mknet.sh" "$out/core.v" "$out/net"
step certificates python3 "$here/prove.py" "$out/net/net.btor" "$out/proj"           # writes modules; CaDiCaL finds the refutations
cd "$out/proj"
HAND="Base Rv32 Implements Cond Cut Sim Shift Mean Expand Divide Multiply Signs"; GEN="Net Clauses Steps Regs Say"; LAST="Alu Classes Read Exec Core Sys Mem Bus Long Theorem"
{ for m in $HAND $GEN $LAST; do echo "pub mod $m"; done; for g in src/G_*.antt; do echo "pub mod $(basename "$g" .antt)"; done; } > src/Lib.antt
step clauses "$ANTT" check $opts src/Clauses.antt
step goals sh -c "ls src/G_*.antt | xargs -P ${JOBS:-4} -n 1 \"$ANTT\" check $opts > \"$out/goals.txt\" 2>&1" || { grep -v 'admitted\|: note' "$out/goals.txt" | head -20; exit 1; }
step theorem "$ANTT" check $opts src
[ "${CORE:-1}" != 0 ] || { echo "not rechecked by the proved kernel (CORE=0): no OUT/proved.txt"; exit 0; }
T="implements runs other-clocks starts interrupts-first one-more-at-most requests own-answer stands ends idle-at-first"
shows=; for t in $T; do shows="$shows --show core.Theorem.$t"; done
step kernel "$BIN/antt-core" --kernel proved --allow-native-ext nat $opts $shows "$out/cache" > "$out/kernel.txt" || { tail -5 "$out/kernel.txt"; exit 1; }
grep -E '^-- it rests|^passed$' "$out/kernel.txt"
[ "$(grep -c '^-- it rests.*axioms: none' "$out/kernel.txt")" = "$(echo $T | wc -w)" ] && grep -qx passed "$out/kernel.txt" || { echo "a theorem is missing or rests on an axiom: $out/kernel.txt" >&2; exit 1; }
echo "$name $sum: $T" > "$out/proved.txt"
echo; cat "$out/times.txt"; cat "$out/proved.txt"
