#!/bin/sh
# SPDX-License-Identifier: MIT
# Run from repository root. Stage into a fresh absolute build directory.
set -eu
out=$1
# Stage the other branch's refinement without checking it out or merging it.
rev=85b5941262e84f5197be146349482c19880d78e2
git archive "$rev" proof/cmdmerge > "$out/dependency.tar"
tar -xf "$out/dependency.tar" -C "$out"
cp proof/*.py proof/env.sh "$out/proof/"
cp -R proof/src "$out/proof/"
CORE=0 sh "$out/proof/cmdmerge/prove.sh" "$out/merge" > "$out/merge.log"
