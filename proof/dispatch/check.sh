#!/bin/sh
# SPDX-License-Identifier: MIT
set -eu
. proof/env.sh
image=${1:?linked .bin with sibling ELF}
mkdir -p proof/build
out=${OUT:-$(mktemp -d "$PWD/proof/build/dispatch.XXXXXXXX")}
echo "Results in $out"
project "$out" proj ""
export ANTT_CACHE_DIR=$out/cache
src=$out/proj/src
cp proof/src/Base.antt proof/src/Rv32.antt proof/loops/Slice.antt proof/dispatch/Batch.antt proof/dispatch/Queue.antt proof/dispatch/Dispatch.antt proof/dispatch/Schedule.antt proof/dispatch/Window.antt proof/dispatch/Resume.antt "$src/"
printf 'pub mod Base\npub mod Rv32\npub mod Slice\npub mod Batch\npub mod Queue\n' > "$src/Lib.antt"
PYTHONPATH=proof/loops python3 proof/dispatch/generate_batch.py "$image" "$src"
echo 'pub mod Receive' >> "$src/Lib.antt"
printf 'pub mod Sites\npub mod Resume\npub mod Requeue\npub mod Notify\npub mod Window\npub mod Restore\npub mod Dequeue\npub mod Enqueue\npub mod Pick\npub mod Invoke\npub mod Callback\npub mod Driver\npub mod Dispatch\npub mod Schedule\n' >> "$src/Lib.antt"
cd "$out/proj"
"$ANTT" check $opts src > "$out/check.log" 2>&1 || { tail -50 "$out/check.log"; exit 1; }
"$BIN/antt-core" --kernel proved --allow-native-ext nat $opts --show core.Resume.afterParser --show core.Resume.afterRadio --show core.Requeue.again --show core.Notify.notify --show core.Restore.restore --show core.Batch.run --show core.Queue.select --show core.Dequeue.singleton --show core.Dequeue.multiple --show core.Enqueue.duplicate --show core.Enqueue.append --show core.Schedule.fromEnqueue --show core.Schedule.scheduled --show core.Receive.progress --show core.Receive.read --show core.Dispatch.service --show core.Dispatch.first "$ANTT_CACHE_DIR" > "$out/kernel.txt"
grep -E '^-- it rests|^passed$' "$out/kernel.txt"
test "$(grep -c '^-- it rests.*axioms: none' "$out/kernel.txt")" = 17
grep -qx passed "$out/kernel.txt"
