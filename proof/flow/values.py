# SPDX-License-Identifier: MIT
"""Forward RV32 register expressions at a fixed point, with ABI call summaries."""
from collections import deque

from bounds import alternatives, RETURN
from spend import bv

SAVED = {"x0", "x2", "x3", "x4", "x8", "x9"} | {f"x{k}" for k in range(18, 28)}
BINARY = dict(add="bvadd", sub="bvsub", **{"and": "bvand", "or": "bvor", "xor": "bvxor"})
IMMEDIATE = dict(addi="bvadd", andi="bvand", ori="bvor", xori="bvxor",
                 slli="bvshl", srli="bvlshr", srai="bvashr")


def update(i, regs):
    op, args = i.op, i.args
    if op == "mv":
        return regs.get(args[1])
    if op in ("li", "lui"):
        return bv(int(args[1], 0) << (12 if op == "lui" else 0))
    if op in BINARY or op in IMMEDIATE:
        a = regs.get(args[0] if len(args) == 2 else args[1])
        b = bv(int(args[-1], 0)) if op in IMMEDIATE else regs.get(args[-1])
        if a and b and len(a)+len(b) < 4096:
            return f"({BINARY.get(op) or IMMEDIATE[op]} {a} {b})"
    return None


def values(code, root, inputs, returns):
    """Known expressions must agree at joins. A named call result means its latest value."""
    todo = deque([root])
    states = {root: {**inputs, "x0": bv(0)}}
    while todo:
        pc = todo.popleft()
        i = code[pc]
        paths = alternatives(i)
        regs = states[pc].copy()
        if paths == RETURN:
            continue
        if i.op == "jalr" and (i.args[0] == "x1" or len(i.raw) == 2):
            paths = ((None, pc+len(i.raw)),)
        if not paths:
            raise ValueError(f"unsupported control flow at {pc:#x}")
        if len(paths[0]) == 2:
            name = returns.get(paths[0][0])
            regs = {r: v for r, v in regs.items() if r in SAVED and
                    (not name or name not in v.replace("(", " ").replace(")", " ").split())}
            if name:
                regs["x10"] = name
        elif len(paths) == 1 and i.op not in {"sb", "sh", "sw", "swsp", "nop", "fence", "jal", "j"}:
            rd = i.args[0]
            val = update(i, regs)
            if rd != "x0":
                if val:
                    regs[rd] = val
                else:
                    regs.pop(rd, None)
        for path in paths:
            dest = path[-1]
            if dest not in code or code[dest].symbol != i.symbol:
                raise ValueError(f"unexpected exit at {pc:#x}")
            common = regs if dest not in states else {
                r: v for r, v in regs.items() if states[dest].get(r) == v}
            if states.get(dest) != common:
                states[dest] = common
                todo.append(dest)
    return states


def leaf_paths(code, root, inputs, loads, visits=2, limit=8192):
    """Yield (guard, result, trace). A path past the visit cap is a failing obligation."""
    from spend import guard
    todo = [(root, {**inputs, "x0": bv(0)}, (), ())]
    while todo:
        pc, regs, tests, path = todo.pop()
        limit -= 1
        if limit < 0:
            raise ValueError("leaf exploration incomplete")
        if path.count(pc) >= visits:
            yield tests, None, (*path, pc)
            continue
        i = code[pc]
        choices = alternatives(i)
        path = (*path, pc)
        if choices == RETURN:
            if "x1" in regs or "x10" not in regs:
                raise ValueError("unknown link or return value")
            yield tests, regs["x10"], path
        elif len(choices) == 2:
            cond = guard(i, regs)
            for taken, option in enumerate(choices):
                todo.append((option[0], regs, (*tests, cond if taken else f"(not {cond})"), path))
        elif choices and len(choices[0]) == 1:
            if i.op not in ("j", "jal", "nop"):
                regs = regs.copy()
                if i.op in ("lw", "lhu", "lbu"):
                    off, base = i.args[1].rstrip(")").split("(")
                    expr = loads[(regs[base], int(off, 0), i.op)]
                else:
                    expr = update(i, regs)
                if not expr or i.args[0] == "x1":
                    raise ValueError(f"unsupported leaf instruction at {pc:#x}")
                if i.args[0] != "x0":
                    regs[i.args[0]] = expr
            todo.append((choices[0][0], regs, tests, path))
        else:
            raise ValueError(f"expected a leaf at {pc:#x}")
