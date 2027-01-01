# SPDX-License-Identifier: MIT
"""Compare linked writer effects with the abstract ring operations."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess

from replay import PREFIX, UPDATE, DIST, CLOSE, READ, MOVE, END
from codec import WRITE
from bounds import analyse, alternatives
from effects import paths, contract
from endpoints import bindings
from spend import bv, narrow

APPEND = PREFIX+"13InFrameAppendEh"
DISCARD = PREFIX+"14InFrameDiscardEv"
START = PREFIX+"12InFrameBeginENS1_8PriorityE"
RESERVE = PREFIX+"19InFrameBeginSegmentEv"
RESET = PREFIX+"12InFrameResetERKNS1_13WritePositionE"
POSITION = PREFIX+"18InFrameGetPositionERNS1_13WritePositionE"
OVERWRITE = PREFIX+"16InFrameOverwriteERKNS1_13WritePositionEPKht"
ARITY = {PREFIX+CLOSE: 2, RESERVE: 1, UPDATE: 4, DIST: 4, WRITE: 4, PREFIX+READ: 3, PREFIX+MOVE: 1, DISCARD: 1, APPEND: 2}


def field(off):
    return f"(bvadd in10 {bv(off)})"


def lw(off):
    return "lw", field(off)


def sw(off, value):
    return "sw", field(off), value


def ret(value=None):
    return "return", value


def cases(roots):
    def call(name, *args):
        return (("call", roots[name]), "in10", *args)

    zero, one, idle, full = map(bv, range(4))
    discard = call(DISCARD)
    relocate = (("tail", roots[PREFIX+MOVE]), "in10")
    for d in (0, 1):
        direct = bv(d)
        own, opposite = 32+4*d, 36-4*d
        direction = f"(= read0 {direct})"
        pub = [lw(28), call(PREFIX+CLOSE, zero), lw(28), lw(40), lw(own), sw(48, "read3"),
               sw(own, "read2"), lw(12)]
        done = [sw(28, idle), ret(zero)]
        yield f"publish{d}", PREFIX+END, [direction, "(= read0 read1)"], [
            (f"(= read4 {zero})", pub+done),
            (f"(distinct read4 {zero})", pub+[lw(16),
                ("indirect", f"(bvand read4 {bv(0xfffffffe)})", "read5", "read3", direct, "in10")]+done)]
        prefix = [lw(28), lw(44), call(UPDATE, "read1", one, direct), lw(opposite)]
        yield f"append{d}", APPEND, [direction], [
            ("(= result0 read2)", prefix+[discard, ret(full)]),
            ("(distinct result0 read2)", prefix+[
                ("sb", "read1", narrow("in11", 8)), sw(44, "result0"), ret(zero)])]
        yield f"discard{d}", DISCARD, [direction], [
            ("true", [lw(28), lw(own), sw(28, idle), sw(44, "read1"), sw(40, "read1"), relocate])]
        yield f"start{d}", START, [f"(= in11 {direct})", direction], [
            ("true", [discard, sw(28, direct), lw(28), lw(own), sw(44, "read1"), sw(40, "read1"), ret()])]

        # When opening a fresh segment, reserve exactly two bytes. A failed
        # append already discarded the frame, so no header write may follow.
        head = [lw(40), lw(44)]
        reserve = head+[lw(28), lw(own), call(APPEND, zero)]
        both = reserve+[call(APPEND, zero)]
        flags = f"(ite (= read0 read3) {bv(0x8000)} {zero})"
        yield f"reserve{d}", RESERVE, [f"(= read2 {direct})", "(= read4 read2)", "(= read5 read0)"], [
            ("(distinct read0 read1)", head+[ret(zero)]),
            (f"(and (= read0 read1) (distinct result0 {zero}))", reserve+[ret(full)]),
            (f"(and (= read0 read1) (= result0 {zero}) (distinct result1 {zero}))", both+[ret(full)]),
            (f"(and (= read0 read1) (= result0 {zero}) (= result1 {zero}))",
             both+[lw(28), lw(40), call(WRITE, "read0", flags, direct), ret(zero)])]

        close = [lw(28), lw(44), lw(40), call(DIST, "read2", "read1", direct)]
        encoded = f"(bvor (bvand result1 {bv(0xc000)}) (bvsub result0 {idle}))"
        yield f"close{d}", PREFIX+CLOSE, [direction, f"(= in11 {zero})", "(= read3 read1)",
            f"(bvule result0 {bv(16385)})", f"(= (bvand result1 {bv(0x3fff)}) {zero})"], [
            (f"(bvult result0 {idle})", close+[sw(44, "read2"), ret()]),
            (f"(bvuge result0 {idle})", close+[call(PREFIX+READ, "read2", direct),
                call(WRITE, "read2", encoded, direct), lw(44), sw(40, "read1"), ret()])]
    writing = f"(distinct read0 {idle})"
    saved = "(= read1 read2)"
    yield "position", POSITION, [], [
        (f"(= read0 {idle})", [lw(28), ret(bv(13))]),
        (f"(and {writing} (distinct result0 {zero}))", [lw(28), call(RESERVE), ret(full)]),
        (f"(and {writing} (= result0 {zero}))", [lw(28), call(RESERVE), lw(44),
            ("sw", "in11", "read1"), lw(40), ("sw", f"(bvadd in11 {bv(4)})", "read2"), ret(zero)])]
    position = [lw(28), lw(40), ("lw", f"(bvadd in11 {bv(4)})")]
    measure = position+[lw(44), call(DIST, "read1", "read3", "read0"), ("lw", "in11"),
                        call(DIST, "read1", "read4", "read0")]
    invalid = [(f"(= read0 {idle})", [lw(28), ret(bv(13))]),
               (f"(and {writing} (not {saved}))", position+[ret(bv(7))])]
    yield "reset", RESET, [], invalid+[
        (f"(and {writing} {saved} (bvuge result1 result0))", measure+[ret(bv(7))]),
        (f"(and {writing} {saved} (bvult result1 result0))", measure+[sw(44, "read4"), ret(zero)])]
    yield "publish_idle", PREFIX+END, [f"(= read0 {idle})"], [("true", [lw(28), ret(bv(13))])]
    yield "idle", DISCARD, [f"(= read0 {idle})"], [("true", [lw(28), relocate])]
    yield "put16", WRITE, [], [("true", [
        ("sb", "in11", narrow(f"(bvlshr in12 {bv(8)})", 8)),
        call(UPDATE, "in11", one, "in13"), ("sb", "result0", narrow("in12", 8)), ret()])]
    value = f"(bvor (bvshl {narrow('read0', 8)} {bv(8)}) {narrow('read1', 8)})"
    yield "get16", PREFIX+READ, [], [("true", [
        ("lbu", "in11"), call(UPDATE, "in11", one, "in12"), ("lbu", "result0"), ret(value)])]


def solve(smt, count):
    result = subprocess.run([os.getenv("Z3", "z3"), "-in", "-T:15"], input=smt, text=True,
                            capture_output=True, check=True)
    return result.stdout.split() == ["sat"]*count + ["unsat"]


def overwrite(code, roots, arities):
    # Cut at the loop guard. Verify entry and an arbitrary iteration independently.
    branches = [i for i in code.values() if i.symbol == OVERWRITE and i.op == "bnez"
                and int(i.args[-1], 16) < i.pc]
    if len(branches) != 1:
        raise ValueError("need one overwrite loop guard")
    header, = branches
    head, done = header.pc, alternatives(header)[0][0]
    regs = ("x8", "x9", "x18", "x19")
    def distance(a, b):
        return (("call", roots[DIST]), "in10", a, b, "read0")
    position = [lw(28), lw(40), ("lw", f"(bvadd in11 {bv(4)})")]
    measure = position+[lw(44), distance("read1", "read3"), ("lw", "in11"), distance("read1", "read4")]
    active = f"(distinct read0 {bv(2)})"
    fits = "(bvule (bvadd result1 in13) result0)"
    short = lambda x: f"(bvule {x} {bv(65535)})"
    entry = [(f"(not {active})", [lw(28), ret(bv(13))]),
             (f"(and {active} (distinct read1 read2))", position+[ret(bv(7))]),
             (f"(and {active} (= read1 read2) (not {fits}))", measure+[ret(bv(7))]),
             (f"(and {active} (= read1 read2) {fits})",
              measure+[(("at", head), "in13", "in10", "read4", "in12")])]
    body = [(f"(= in8 {bv(0)})", [(("at", done),)]),
            (f"(distinct in8 {bv(0)})", [
                ("lbu", "in19"), ("sb", "in18", narrow("read0", 8)),
                ("lw", f"(bvadd in9 {bv(28)})"),
                (("call", roots[UPDATE]), "in9", "in18", bv(1), "read1"),
                (("at", head), f"(bvsub in8 {bv(1)})", "in9", "result0", f"(bvadd in19 {bv(1)})")])]
    for name, root, stops, assume, expected in [
            ("overwrite_entry", roots[OVERWRITE], {head: regs}, list(map(short, ["result0", "result1", "in13"])), entry),
            ("overwrite_step", head, {head: regs, done: ()}, [short("in8")], body)]:
        runs = list(paths(code, root, arities, stops=stops))
        yield name, contract(runs, assume, expected), dict(entry=hex(root),
            symbol=OVERWRITE, cases=len(expected), paths=len(runs))


def checks(code):
    roots = {}
    for pc, i in code.items():
        roots[i.symbol] = min(pc, roots.get(i.symbol, pc))
    arities = {roots[k]: v for k, v in ARITY.items()}
    yield from bindings(code, roots)
    yield from overwrite(code, roots, arities)
    for name, symbol, assumptions, expected in cases(roots):
        indirect = {pc: 4 for pc, i in code.items() if i.symbol == PREFIX+END and i.op == "jalr"}
        runs = list(paths(code, roots[symbol], arities, indirect=indirect))
        yield name, contract(runs, assumptions, expected), dict(entry=hex(roots[symbol]),
            symbol=symbol, cases=len(expected), paths=len(runs))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("binary", type=Path)
    parser.add_argument("out", type=Path)
    args = parser.parse_args()
    image, code, _, _ = analyse(args.binary)
    args.out.mkdir(parents=True, exist_ok=True)
    results = {}
    for name, smt, info in checks(code):
        (args.out/f"{name}.smt2").write_text(smt)
        results[name] = dict(info, checked=solve(smt, info["cases"]))
        print(name, results[name]["checked"])
    (args.out/"writer.json").write_text(json.dumps(dict(
        sha256=hashlib.sha256(image).hexdigest(), results=results), indent=2)+"\n")
    raise SystemExit(not all(item["checked"] for item in results.values()))
