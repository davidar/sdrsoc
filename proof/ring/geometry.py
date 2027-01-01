# SPDX-License-Identifier: MIT
"""Check linked ring arithmetic and discharge every additional-loop path."""
import argparse
import hashlib
import json
import re
from pathlib import Path

from codec import DIST, UPDATE, analyse, bv, solve
from values import leaf_paths


def modular(spec):
    """Lower the unsigned add/sub fragment. Unsupported operations fail to parse."""
    spec = spec.replace("(set-logic QF_BV)", """(set-logic QF_LIA)
(define-fun plus ((a Int) (b Int)) Int (mod (+ a b) 4294967296))
(define-fun minus ((a Int) (b Int)) Int (mod (- a b) 4294967296))""")
    spec = spec.replace("(_ BitVec 32)", "Int")
    spec = re.sub(r"#x([0-9a-f]{8})", lambda m: str(int(m[1], 16)), spec)
    spec = re.sub(r"\(declare-const (\w+) Int\)",
                  r"\g<0>\n(assert (and (<= 0 \1) (< \1 4294967296)))", spec)
    for before, after in [("bvadd", "plus"), ("bvsub", "minus"), ("bvult", "<"),
                          ("bvuge", ">="), ("bvule", "<=")]:
        spec = spec.replace("("+before+" ", "("+after+" ")
    return spec


def query(code, symbol):
    root = min(pc for pc, i in code.items() if i.symbol == symbol)
    move = symbol == UPDATE
    arg = "amount" if move else "dest"
    loads = {("obj", 0, "lw"): "base", ("obj", 4, "lw"): "end", ("obj", 8, "lhu"): "size"}
    paths = list(leaf_paths(code, root, {"x10": "obj", "x11": "ptr", "x12": arg,
                                        "x13": "direction"}, loads))
    # Compare against object-relative offsets. Backward offsets increase
    # in the opposite direction. Arithmetic below stays below 2*size.
    bad, reached = [], []
    for tests, value, trace in paths:
        cond = f"(and true {' '.join(tests)})"
        if value is None:
            bad.append(cond)
        else:
            bad.append(f"(and {cond} (distinct {value} expected))")
            reached.append(len(trace))
    if not reached:
        raise ValueError("missing returns")
    spec = f"""(set-logic QF_BV)
(declare-const base (_ BitVec 32))
(declare-const size (_ BitVec 32))
(declare-const direction (_ BitVec 32))
(declare-const ptr (_ BitVec 32))
(declare-const dest (_ BitVec 32))
(declare-const amount (_ BitVec 32))
(define-fun forward () Bool (= direction {bv(0)}))
(define-fun end () (_ BitVec 32) (bvadd base size))
(define-fun x () (_ BitVec 32) (bvsub ptr base))
(define-fun y () (_ BitVec 32) (bvsub dest base))
(define-fun norm ((a (_ BitVec 32))) (_ BitVec 32) (ite (bvult a size) a (bvsub a size)))
(define-fun shifted () (_ BitVec 32)
    (bvadd base (norm (ite forward (bvadd x amount) (bvsub (bvadd x size) amount)))))
(define-fun distance () (_ BitVec 32)
    (norm (ite forward (bvsub (bvadd y size) x) (bvsub (bvadd x size) y))))
(define-fun expected () (_ BitVec 32) {'shifted' if move else 'distance'})
(assert (and (bvule {bv(3)} size) (bvule size {bv(65535)})))
(assert (bvule size base))
(assert (bvule base (bvsub {bv(0xffffffff)} (bvadd size size))))
(assert (bvule direction {bv(1)}))
(assert (bvult x size))
(assert (bvult y size))
(assert (bvule amount size))
(check-sat)
(assert (or {' '.join(bad)}))
(check-sat)
"""
    # For the add/subtract loop use exact integer residues. This avoids
    # bit-blasting a three-way comparison with a symbolic buffer size.
    if move:
        spec = modular(spec)
    return spec, dict(root=hex(root), max_instructions=max(reached), returns=len(reached),
                      over_limit=len(paths)-len(reached))


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("binary", type=Path)
    p.add_argument("out", type=Path)
    args = p.parse_args()
    image, code, _, _ = analyse(args.binary)
    args.out.mkdir(parents=True, exist_ok=True)
    results = {}
    for name, symbol in (("advance", UPDATE), ("distance", DIST)):
        smt, result = query(code, symbol)
        (args.out/f"{name}.smt2").write_text(smt)
        result["checked"] = solve(smt)
        results[name] = result
        print(name, result)
    report = dict(sha256=hashlib.sha256(image).hexdigest(), results=results)
    (args.out/"geometry.json").write_text(json.dumps(report, indent=2)+"\n")
    raise SystemExit(not all(r["checked"] for r in results.values()))
