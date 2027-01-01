# SPDX-License-Identifier: MIT
"""Check if taking a backward branch after a direct call consumes a memory counter."""
import argparse
from collections import Counter, defaultdict
import hashlib
import json
import os
from pathlib import Path
import subprocess

from bounds import analyse, alternatives, RETURN

WIDTH = dict(lb=8, lbu=8, lh=16, lhu=16, lw=32, sb=8, sh=16, sw=32)
STORES = {"sb", "sh", "sw"}
LOADS = {"lbu", "lhu", "lw"}


def closure(code, root):
    seen, work = set(), [root]
    while work:
        pc = work.pop()
        if pc in seen:
            continue
        seen.add(pc)
        for option in alternatives(code[pc]):
            work.extend(option)
    return seen


def corridor(code, header, call):
    """PCs on routes to call within the interval, treating direct calls as returning."""
    reverse = defaultdict(set)
    seen, todo = set(), [header]
    while todo:
        pc = todo.pop()
        if pc in seen or not header <= pc <= call or pc not in code:
            continue
        seen.add(pc)
        if pc == call:
            continue
        for path in alternatives(code[pc]):
            if path:
                reverse[path[-1]].add(pc)
                todo.append(path[-1])
    if call not in seen:
        return []
    inside, todo = set(), [call]
    while todo:
        pc = todo.pop()
        if pc not in inside:
            inside.add(pc)
            todo.extend(reverse[pc])
    return sorted(inside)


def round_cost(code, cost, route, call, branch):
    """Bound one trip or earlier exit. Keep every unbounded direct call as a term."""
    # Count every site once, including mutually exclusive sites. A cycle within
    # the prefix would invalidate this sum. Check acyclicity by removing leaves.
    needs, terms = {}, Counter()
    fixed = 1  # final conditional branch
    inside = set(route)
    for pc in route:
        opts = alternatives(code[pc])
        if not opts:
            return None
        fixed += 1
        if len(opts[0]) == 2:
            root = opts[0][0]
            if root in cost:
                fixed += cost[root]
            else:
                terms[hex(root)] += 1
        dests = {path[-1] for path in opts if path}
        if pc != call and branch in dests:
            return None
        needs[pc] = dests & inside
    while needs:
        leaves = {pc for pc, deps in needs.items() if not deps}
        if not leaves:
            return None
        needs = {pc: deps-leaves for pc, deps in needs.items() if pc not in leaves}
    return dict(fixed=fixed, calls=dict(terms))


def candidates(code, cost):
    """Match by control flow and operands only. A match is a conjecture."""
    for i in code.values():
        opts = alternatives(i)
        if len(opts) != 1 or len(opts[0]) != 2:
            continue
        root, branch = opts[0]
        if root not in cost or branch not in code:
            continue
        edges = alternatives(code[branch])
        if len(edges) != 2 or edges[1][0] > i.pc:
            continue
        route = corridor(code, edges[1][0], i.pc)
        if not route:
            continue
        body = closure(code, root)
        for pc in sorted(body):
            store = code[pc]
            if store.op not in STORES:
                continue
            if not any((a := code.get(pc-n)) and len(a.raw) == n and a.pc in body
                       and a.op == "addi" and a.args[-1] == "-1" and a.args[0] == store.args[0]
                       for n in (2, 4)):
                continue
            reads = [p for p in sorted(body) if code[p].op in LOADS
                     and WIDTH[code[p].op] == WIDTH[store.op] and code[p].args[1] == store.args[1]]
            if reads:
                yield dict(round_cost=round_cost(code, cost, route, i.pc, branch),
                           route=route, call=i.pc, callee=root, branch=branch, target=edges[1][0],
                           store=pc, reads=reads, bits=WIDTH[store.op], symbol=i.symbol)


def bv(n):
    return f"#x{n & 0xffffffff:08x}"


def narrow(expr, bits):
    return expr if bits == 32 else f"((_ zero_extend {32-bits}) ((_ extract {bits-1} 0) {expr}))"


def guard(i, regs):
    x, y = regs[i.args[0]], regs[i.args[1]] if len(i.args) == 3 else bv(0)
    op = dict(beq="=", beqz="=", bne="distinct", bnez="distinct", bltu="bvult",
              bgeu="bvuge", blt="bvslt", bge="bvsge")[i.op]
    return f"({op} {x} {y})"


def queries(code, site, limit=20000):
    """Overapproximate all normal returning paths. Unknown results are unconstrained."""
    decl = ["(set-logic QF_BV)", "(declare-const initial (_ BitVec 32))"]
    def fresh():
        name = f"v{len(decl)}"
        decl.append(f"(declare-const {name} (_ BitVec 32))")
        return name
    regs = {f"x{k}": fresh() for k in range(2, 32)}
    regs.update(x0=bv(0), x1=bv(site["branch"]))
    start = narrow("initial", site["bits"])
    pending = [((site["callee"],), regs, start, ())]
    paths, bad = [], []
    while pending:
        limit -= 1
        if limit < 0:
            raise OverflowError("path exploration limit")
        stack, regs, cell, conditions = pending.pop()
        if not stack:
            tests = (*conditions, guard(code[site["branch"]], regs))
            paths.append(f"(and {' '.join(tests)})")
            bad.append(f"(and {paths[-1]} (bvuge {cell} {start}))")
            continue
        pc, *tail = stack
        i = code[pc]
        opts = alternatives(i)
        if not opts:
            raise ValueError(f"unsupported PC in bounded closure {pc:#x}")
        if len(opts) == 2:
            test = guard(i, regs)
            for taken, opt in enumerate(opts):
                pending.append(((*opt, *tail), regs, cell,
                                (*conditions, test if taken else f"(not {test})")))
            continue
        regs = regs.copy()
        op, a = i.op, i.args
        if pc == site["store"]:
            cell = narrow(regs[a[0]], site["bits"])
        elif pc in site["reads"]:
            regs[a[0]] = cell
        elif len(opts[0]) == 2:
            regs["x1"] = bv(opts[0][1])
        elif opts == RETURN or op in STORES | {"swsp", "fence", "nop", "j", "jal"}:
            pass
        elif op == "mv":
            regs[a[0]] = regs[a[1]]
        elif op == "li":
            regs[a[0]] = bv(int(a[1], 0))
        elif op == "addi":
            src = a[0] if len(a) == 2 else a[1]
            regs[a[0]] = f"(bvadd {regs[src]} {bv(int(a[-1], 0))})"
        elif a and a[0] in regs:
            # Remaining supported arithmetic, CSR and load instructions only
            # change rd. Memory side effects are excluded by the cell contract.
            regs[a[0]] = fresh()
        else:
            raise ValueError(f"unclassified instruction at {pc:#x}")
        regs["x0"] = bv(0)
        pending.append(((*opts[0], *tail), regs, cell, conditions))
    if not paths:
        raise ValueError("no return paths")
    decl += [f"(assert (or {' '.join(paths)}))", "(check-sat)",
             f"(assert (or {' '.join(bad)}))", "(check-sat)"]
    return "\n".join(decl)+"\n", len(paths)


def check(code, site):
    smt, paths = queries(code, site)
    result = subprocess.run([os.getenv("Z3", "z3"), "-in", "-T:15"], input=smt, text=True,
                            capture_output=True, check=True)
    status = {("sat", "unsat"): "decreases", ("sat", "sat"): "open",
              ("unsat", "unsat"): "unreachable"}.get(tuple(result.stdout.split()), "unknown")
    return status, smt, paths


def prove(code, site):
    status, smt, paths = check(code, site)
    if status == "decreases":
        # Drop read coherence premises whenever the same result still follows.
        for pc in site["reads"]:
            trial = dict(site, reads=[p for p in site["reads"] if p != pc])
            result, script, _ = check(code, trial)
            if result == status:
                site, smt = trial, script
    return dict(site, status=status, paths=paths), smt


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("binary", type=Path)
    parser.add_argument("out", type=Path)
    args = parser.parse_args()
    image, code, _, cost = analyse(args.binary)
    args.out.mkdir(parents=True, exist_ok=True)
    sites = []
    for site in candidates(code, cost):
        try:
            row, smt = prove(code, site)
            name = f"edge-{row['branch']:x}-{row['store']:x}.smt2"
            (args.out/name).write_text(smt)
            row["script"] = name
        except OverflowError:
            row = dict(site, status="limit")
        sites.append(row)
        print(hex(row["branch"]), row["status"], row["symbol"], [hex(p) for p in row["reads"]])
    report = dict(sha256=hashlib.sha256(image).hexdigest(), sites=sites)
    (args.out/"spend.json").write_text(json.dumps(report, indent=2)+"\n")
