#!/bin/sh
# SPDX-License-Identifier: MIT
# Type-check the instruction set model (src/Rv32.antt) and the form of the statement: sh check.sh OUT   (OUT/isa is what cosim.py and sail_ref.py take)
set -eu
here=$(cd "$(dirname "$0")" && pwd); . "$here/env.sh"; mkdir -p "$1"; out=$(cd "$1" && pwd)
export ANTT_CACHE_DIR=$out/cache; project "$out" isa ""
for m in Base Rv32 Implements; do cp "$here/src/$m.antt" "$out/isa/src/"; echo "pub mod $m"; done > "$out/isa/src/Lib.antt"
cd "$out/isa"; exec "$ANTT" check src
