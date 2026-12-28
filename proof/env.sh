# SPDX-License-Identifier: MIT
# Read by the scripts here. What they need:
#   RATTLE    a checkout of https://github.com/davidar/rattle at the commit rattle.commit names (its antt/lib/sat is the proof library)
#   BIN       where antt and antt-core are; default: where cargo puts them in that checkout
#   YOSYS, CADICAL   default: from PATH
: "${RATTLE:?set RATTLE to a checkout of davidar/rattle at the commit rattle.commit names}"
RATTLE=$(cd "$RATTLE" && pwd); BIN=${BIN:-$RATTLE/antt/target/release}; L=$RATTLE/antt/lib
[ -d "$L/sat" ] || { echo "$L/sat is not there: is RATTLE at the commit rattle.commit names?" >&2; exit 2; }
[ -x "$BIN/antt" ] && [ -x "$BIN/antt-core" ] || { echo "no antt and antt-core in $BIN (README.md)" >&2; exit 2; }
export ANTT="$BIN/antt" PYTHONDONTWRITEBYTECODE=1
opts="--step-limit 1000000000000 --memory-limit 14GiB"
# an AnTT project in $1/$2, with the libraries $3 mounted besides native and std
project() {
  mkdir -p "$1/$2/src"
  echo "{\"name\": \"core\", \"mounts\": {\"native\": \"$L/native\", \"std\": \"$L\"$3}, \"native-extensions\": [\"nat\"], \"axioms\": []}" > "$1/$2/antt-project.json"
}
