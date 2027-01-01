# SPDX-License-Identifier: MIT
"""Check the producer/consumer length expressions recovered from linked RV32 code."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess

from replay import END, PREP, REMOVE, READ, PREFIX, CLOSE, DIST, UPDATE
from bounds import analyse, alternatives
from values import values
from spend import bv

WRITE = PREFIX+"13WriteUint16AtEPhtNS1_9DirectionE"


def expressions(code):
    roots = {}
    for pc, i in code.items():
        roots[i.symbol] = min(pc, roots.get(i.symbol, pc))
    results = {roots[DIST]: "distance", roots[PREFIX+READ]: "header"}

    def args_at(name, target, reg, inputs=None):
        states = values(code, roots[name], inputs or {}, results)
        args = {}
        for pc, state in states.items():
            paths = alternatives(code[pc])
            if paths and len(paths[0]) == 2 and paths[0][0] == roots[target]:
                if reg not in state:
                    raise ValueError(f"unknown {reg} at {pc:#x}")
                args[hex(pc)] = state[reg]
        if not args:
            raise ValueError(f"no call of {target} from {name}")
        return args
    return dict(flags=args_at(PREFIX+END, PREFIX+CLOSE, "x11"),
                encode=args_at(PREFIX+CLOSE, WRITE, "x12", {"x11": "flags"}),
                prepare=args_at(PREFIX+PREP, UPDATE, "x12"),
                remove=args_at(PREFIX+REMOVE, UPDATE, "x12"))


def query(expr):
    errors = []
    for v in expr["flags"].values():
        errors.append(f"(distinct {v} {bv(0)})")
    flagmask, mask = bv(0xc000), bv(0x3fff)
    expected = f"(bvor (bvand (bvor flags header) {flagmask}) (bvsub distance {bv(2)}))"
    for v in expr["encode"].values():
        errors.append(f"(distinct {v} {expected})")
    for method in ("prepare", "remove"):
        offsets = list(expr[method].values())
        if len(offsets) != (2 if method == "prepare" else 1):
            raise ValueError("unexpected number of reader offsets")
        # Prove decoder for arbitrary full 16-bit input, independently of the writer.
        decoded = f"(bvadd {bv(2)} (bvand wire {mask}))"
        for v in offsets:
            target = decoded if "header" in v else bv(2)
            errors.append(f"(distinct {v.replace('header', 'wire')} {target})")
        if sum("header" in v for v in offsets) != 1:
            raise ValueError("reader lacks a unique length-dependent advance")
    return f"""(set-logic QF_BV)
(declare-const distance (_ BitVec 32))
(declare-const header (_ BitVec 32))
(declare-const flags (_ BitVec 32))
(declare-const wire (_ BitVec 32))
(assert (bvule {bv(2)} distance))
(assert (bvule distance {bv(0x3fff+2)}))
(assert (= (bvand (bvor header flags) {mask}) {bv(0)}))
(assert (bvule wire {bv(65535)}))
(check-sat)
(assert (or {' '.join(errors)}))
(check-sat)
"""


def solve(smt):
    ans = subprocess.run([os.getenv("Z3", "z3"), "-in", "-T:15"], text=True,
                         input=smt, capture_output=True, check=True)
    return ans.stdout.split() == ["sat", "unsat"]


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("binary", type=Path)
    parser.add_argument("out", type=Path)
    args = parser.parse_args()
    image, code, _, _ = analyse(args.binary)
    expr = expressions(code)
    smt = query(expr)
    args.out.mkdir(parents=True, exist_ok=True)
    (args.out/"codec.smt2").write_text(smt)
    ok = solve(smt)
    report = dict(sha256=hashlib.sha256(image).hexdigest(), expressions=expr, checked=ok)
    (args.out/"codec.json").write_text(json.dumps(report, indent=2)+"\n")
    print(report)
    raise SystemExit(not ok)
