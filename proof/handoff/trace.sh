#!/bin/sh
# SPDX-License-Identifier: MIT
set -eu
cd "$(dirname "$0")/../.."
out=$PWD/proof/build/handoff
printf '#include "radio.c"\nunsigned software_owner(void) { return ext_owner; }\n' > "$out/fw/hooks.c"
for v in before after; do
    dir="$out/$v"
    mkdir -p "$dir"
    if [ "$v" = before ]; then
        git show 5375392836032d35f4463f6a9007c212a0a3c49a:firmware/src/rfcat_ep.c > "$dir/rfcat_ep.c"
    else
        cp firmware/src/rfcat_ep.c "$dir/"
    fi
    make -s -C firmware -f Makefile -f ../proof/handoff/trace.mk OUT="$out/fw" \
        TRACE_DIR="$dir" T=rv32-ot RFCAT=1 PYTHON="${PYTHON:-$PWD/.venv/bin/python}" trace
    for case in away timeout done; do "$dir/trace" "$case" > "$dir/$case.txt"; done
done
