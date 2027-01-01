# SPDX-License-Identifier: MIT
"""Induction for two opposing queues in one circular allocation, over all capacities."""
import argparse
from pathlib import Path
import os
import subprocess

# rf, wf, tf are read start, published end and provisional tail of the
# forward queue. rb, wb, tb play those roles in the reverse direction.
KEYS = "rf wf tf rb wb tb".split()
PRELUDE = """(set-logic QF_LIA)
(declare-const n Int)
(assert (>= n 3))
(define-fun valid ((x Int)) Bool (and (<= 0 x) (< x n)))
(define-fun dist ((a Int) (b Int)) Int (ite (<= a b) (- b a) (+ n (- b a))))
(define-fun inc ((x Int)) Int (ite (= (+ x 1) n) 0 (+ x 1)))
(define-fun dec ((x Int)) Int (ite (= x 0) (- n 1) (- x 1)))
(define-fun layout ((rf Int) (wf Int) (tf Int) (rb Int) (wb Int) (tb Int)) Bool
 (and (valid rf) (valid wf) (valid tf) (valid rb) (valid wb) (valid tb)
      (or (= wf tf) (= wb tb))
      (distinct tf tb) (distinct rb rf)
      (= n (+ (dist rf wf) (dist wf tf) (dist tf tb)
              (dist tb wb) (dist wb rb) (dist rb rf)))))
""" + "".join(f"(declare-const {k} Int)\n" for k in KEYS+["x", "head", "remaining"])
PRELUDE += """(assert (valid x))
(define-fun forward ((p Int)) Bool (< (dist rf p) (dist rf wf)))
(define-fun backward ((p Int)) Bool (< (dist p rb) (dist wb rb)))
(define-fun live ((p Int)) Bool (or (forward p) (backward p)))
(define-fun staged ((p Int)) Bool
 (or (< (dist wf p) (dist wf tf)) (< (dist p wb) (dist tb wb))))
"""


def layout(**changes):
    return "(layout "+" ".join(changes.get(k, k) for k in KEYS)+")"


def obligations():
    yield "reset", "true", layout(rf="0", wf="0", tf="0", rb="(- n 1)", wb="(- n 1)", tb="(- n 1)")
    yield "separate", "true", "(not (and (forward x) (backward x)))"
    yield "rewrite", "(staged x)", "(not (live x))"
    for suffix, other, step, front, reverse in [
            ("f", "b", "inc", "rf", "rb"), ("b", "f", "dec", "rb", "rf")]:
        t, w = "t"+suffix, "w"+suffix
        opposite = "w"+other
        single = f"(= {opposite} t{other})"
        nxt = f"({step} {t})"
        def dist(a, b):
            return f"(dist {a} {b})" if suffix == "f" else f"(dist {b} {a})"
        guard = f"(distinct {nxt} {opposite})"
        after = layout(**{t: nxt})
        growth = f"(= {dist(w, nxt)} (+ 1 {dist(w, t)}))"
        yield "append_"+suffix, f"(and {single} {guard})", (
            f"(and {after} {growth} (not (live {t})) (not (staged {t})))")
        yield "full_"+suffix, f"(and {single} (not {guard}))", f"(= {dist(t, opposite)} 1)"
        # The current open segment starts somewhere in the staged arc.
        # A positive count must fit between the requested cursor and the tail.
        segment = f"(and {single} (valid head) (<= {dist(w, 'head')} {dist(w, t)}))"
        length, offset = dist("head", t), dist("head", "x")
        guard = f"(and {segment} (> remaining 0) (<= (+ {offset} remaining) {length}))"
        after = dist("head", f"({step} x)")
        yield "overwrite_"+suffix, guard, (
            f"(and (staged x) (not (live x)) (= {after} (+ 1 {offset})) "
            f"(<= (+ {after} (- remaining 1)) {length}))")
        yield "header_"+suffix, f"(and {segment} (>= {length} 2))", (
            f"(and (staged head) (staged ({step} head)) (distinct head ({step} head)))")
        yield "reset_"+suffix, f"(and {segment} (< {offset} {length}))", (
            f"(and (<= {dist(w, 'x')} {dist(w, t)}) {layout(**{t: 'x'})})")
        yield "discard_"+suffix, single, layout(**{t: w})
        yield "rewind_"+suffix, f"(and {single} (<= {dist(w, 'x')} {dist(w, t)}))", layout(**{t: "x"})
        yield "publish_"+suffix, single, (f"(and {layout(**{w: t})} "
            f"(= {dist(front,t)} (+ {dist(front,w)} {dist(w,t)})))")
        yield "retire_"+suffix, f"(<= {dist(front,'x')} {dist(front,w)})", layout(**{front: "x"})
        new = f"({step} {reverse})"
        yield "relocate_"+suffix, f"(and (= {front} {w}) (= {w} {t}))", layout(**{front:new,w:new,t:new})


def script(cases):
    lines = [PRELUDE]
    for name, guard, conclusion in cases:
        lines += [f"; {name}", "(push 1)"]
        if name != "reset":
            lines.append(f"(assert {layout()})")
        lines += [f"(assert {guard})", "(check-sat)", f"(assert (not {conclusion}))",
                  "(check-sat)", "(pop 1)"]
    return "\n".join(lines)+"\n"


def verify(cases, smt):
    r = subprocess.run([os.getenv("Z3", "z3"), "-in", "-T:20"], input=smt, text=True,
                       capture_output=True, check=True)
    answers = r.stdout.split()
    if len(answers) != len(cases)*2:
        raise ValueError(f"incomplete solver response {answers[-2:]}")
    return [case[0] for i, case in enumerate(cases) if answers[2*i:2*i+2] != ["sat", "unsat"]]


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("output", type=Path)
    args = p.parse_args()
    cases = list(obligations())
    smt = script(cases)
    args.output.write_text(smt)
    failed = verify(cases, smt)
    print(len(cases), "layout obligations, failures", failed)
    raise SystemExit(bool(failed))
