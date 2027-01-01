#!/bin/sh
# SPDX-License-Identifier: MIT
set -eu
cd "$(dirname "$0")/../.."
radio=${1:-proof/build/residue}
for file in old.il current.il cut.ys; do
    test -s "$radio/$file" || { echo "Missing radio fixture $radio/$file" >&2; exit 1; }
done
sh proof/handoff/check.sh
sh proof/handoff/trace.sh
python3 proof/handoff/handoff.py "$radio"
