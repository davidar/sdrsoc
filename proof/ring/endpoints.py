# SPDX-License-Identifier: MIT
"""Constructor, clear and relocation contracts for the two priorities."""
from replay import PREFIX, CLEAR, INIT, MOVE
from effects import paths, contract
from spend import bv, narrow


def bindings(code, roots):
    def at(n):
        return f"(bvadd in10 {bv(n)})"

    def sw(n, value):
        return "sw", at(n), value

    clear = roots[PREFIX+CLEAR]
    for name, method in [("construct", INIT), ("clear", CLEAR), ("relocate", MOVE)]:
        root = roots[PREFIX+method]
        fields = {("lw", at(i)): f"field{i}" for i in (0, 4, 28, 32, 36, 64, 68)}
        fields["lhu", at(8)] = "field8"
        runs = list(paths(code, root, {clear: 1}, fields=fields, visits=2))
        # Reads use the same immutable entry fields on each trip. Reject a
        # path if it reads any prior store address, even after a wrap.
        for run in runs:
            written = set()
            events = []
            for e in run.events:
                if e[0] in ("lw", "lhu", "lbu"):
                    if e[1] in written:
                        raise ValueError("stale field assumption")
                else:
                    if e[0] in ("sw", "sh", "sb"):
                        written.add(e[1])
                    events.append(e)
            run.events = events
        zero, one = bv(0), bv(1)
        last = f"(bvsub field4 {one})"
        conditions = [f"(bvule {bv(3)} field8)", f"(bvule field8 {bv(65535)})",
                      "(bvule field8 field0)", "(= field4 (bvadd field0 field8))",
                      "(bvugt field4 field0)", f"(bvult field4 {bv(0xffffffff)})"]
        end = ("return", None)
        if method == INIT:
            conditions = []
            expected = [("true", [sw(0, "in11"), sw(4, "(bvadd in11 in12)"),
                ("sh", at(8), narrow("in12", 16)), *(sw(n, zero) for n in (12, 16, 20, 24)),
                (("tail", clear), "in10")])]
        elif method == CLEAR:
            expected = [("true", [sw(32, "field0"), sw(36, last), sw(28, bv(2)),
                sw(40, "field0"), sw(44, "field0"), sw(48, zero), sw(52, zero), sw(56, zero),
                ("sh", at(60), bv(65535)), sw(64, "field0"), sw(68, last),
                sw(72, "field0"), sw(76, "field0"), sw(80, "field0"), end])]
        else:
            conditions += [f"(bvule field28 {bv(2)})"]
            for n in (32, 36, 64, 68):
                conditions += [f"(bvule field0 field{n})", f"(bvult field{n} field4)"]
            high = f"(and (= field36 field68) (distinct field28 {one}))"
            low = f"(and (= field32 field64) (distinct field28 {zero}))"
            prior = f"(ite (= field64 field0) {last} (bvsub field64 {one}))"
            following = f"(ite (= field68 {last}) field0 (bvadd field68 {one}))"
            expected = [(high, [sw(36, prior), sw(68, prior), end]),
                        (f"(and (not {high}) {low})", [sw(32, following), sw(64, following), end]),
                        (f"(and (not {high}) (not {low}))", [end])]
        yield name, contract(runs, conditions, expected), dict(entry=hex(root),
            symbol=PREFIX+method, cases=len(expected), paths=len(runs))
