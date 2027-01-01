# SPDX-License-Identifier: MIT
"""Enumerate symbolic load, store and direct-call events for acyclic RV32 routines."""
from dataclasses import dataclass, field
from copy import deepcopy

from bounds import alternatives, RETURN
from spend import bv, guard, narrow
from values import SAVED, update


@dataclass
class State:
    regs: dict = field(default_factory=lambda: {f"x{i}": f"in{i}" for i in range(1, 32)})
    frame: dict = field(default_factory=dict)
    sp: int = 0
    events: list = field(default_factory=list)
    conditions: list = field(default_factory=list)
    visited: tuple = ()
    loads: int = 0
    calls: int = 0

    def access(self, op, args, fields):
        reg, where = args
        off, base = where.rstrip(")").split("(")
        off = int(off, 0)
        if base == "x2":
            slot = self.sp+off
            if not self.sp <= slot <= -4 or slot % 4:
                raise ValueError("stack access outside local frame")
            if op in ("lwsp", "lw"):
                self.regs[reg] = self.frame[slot]
            elif op in ("swsp", "sw"):
                self.frame[slot] = self.regs[reg]
            else:
                raise ValueError("unknown stack access")
            return
        addr = f"(bvadd {self.regs[base]} {bv(off)})"
        if op in ("lw", "lbu", "lhu"):
            name = fields[(op, addr)] if fields is not None else f"read{self.loads}"
            data = narrow(name, {"lw": 32, "lhu": 16, "lbu": 8}[op])
            self.loads += 1
            self.events.append((op, addr))
            self.regs[reg] = data
        else:
            data = narrow(self.regs[reg], {"sw": 32, "sh": 16, "sb": 8}[op])
            self.events.append((op, addr, data))

    def invoke(self, target, arity, tail=False, indirect=False):
        args = tuple(self.regs[f"x{10+i}"] for i in range(arity))
        if indirect:
            self.events.append(("indirect", f"(bvand {target} {bv(0xfffffffe)})", *args))
        else:
            self.events.append((("tail" if tail else "call", target), *args))
        if not tail:
            for r in self.regs:
                if r not in SAVED:
                    self.regs[r] = f"clobber{self.calls}_{r}"
            self.regs["x10"] = f"result{self.calls}"
            self.calls += 1

    def finish(self, tail=False):
        if self.sp:
            raise ValueError("unbalanced frame")
        if not tail:
            self.events.append(("return", self.regs["x10"]))
        for reg in sorted((SAVED-{"x0", "x2"}) | {"x1"}):
            if self.regs[reg] != "in"+reg[1:]:
                raise ValueError(f"lost saved register {reg}")


def paths(code, root, arities, limit=10000, stops=None, indirect=None, fields=None, visits=None):
    """Word-aligned private stack, normal ABI calls, fresh load and call results."""
    initial = State()
    initial.regs["x0"] = bv(0)
    pending = [(root, initial)]
    while pending:
        pc, state = pending.pop()
        limit -= 1
        if stops and pc in stops and state.visited:
            state.events.append((("at", pc), *(state.regs[k] for k in stops[pc])))
            yield state
            continue
        if visits and state.visited.count(pc) >= visits:
            state.events.append(("overflow",))
            yield state
            continue
        if limit < 0 or (not visits and pc in state.visited):
            raise ValueError(f"incomplete effect enumeration at {pc:#x}")
        state.visited += (pc,)
        i, regs = code[pc], state.regs
        choices = alternatives(i)
        if i.op == "jalr" and len(i.raw) == 2 and indirect and pc in indirect:
            state.invoke(regs[i.args[0]], indirect[pc], indirect=True)
            pending.append((pc+2, state))
            continue
        if not choices:
            raise ValueError(f"unsupported effect at {pc:#x}")
        if choices == RETURN:
            state.finish()
            yield state
            continue
        if len(choices) == 2:
            g = guard(i, regs)
            for taken, opt in enumerate(choices):
                fork = deepcopy(state)
                fork.conditions.append(g if taken else f"(not {g})")
                pending.append((opt[0], fork))
            continue
        path = choices[0]
        if len(path) == 2 or code[path[0]].symbol != i.symbol:
            tail = len(path) == 1
            if tail and i.op not in ("j", "jal"):
                raise ValueError(f"unexpected end of routine at {pc:#x}")
            state.invoke(path[0], arities[path[0]], tail)
            if tail:
                state.finish(True)
                yield state
                continue
        elif i.op in ("lw", "lhu", "lbu", "sw", "sh", "sb", "lwsp", "swsp"):
            state.access(i.op, i.args, fields)
        elif i.op not in ("j", "jal", "nop"):
            rd = i.args[0]
            if rd == "x2":
                if i.op not in ("addi", "addi16sp") or i.args[-2] != "x2":
                    raise ValueError("unsupported stack adjustment")
                state.sp += int(i.args[-1], 0)
                if state.sp > 0 or state.sp % 16:
                    raise ValueError("unexpected stack geometry")
                regs[rd] = f"(bvadd in2 {bv(state.sp)})"
            elif i.op == "sltiu":
                regs[rd] = f"(ite (bvult {regs[i.args[1]]} {bv(int(i.args[2], 0))}) {bv(1)} {bv(0)})"
            else:
                result = update(i, regs)
                if not result:
                    raise ValueError(f"unsupported {i.op} at {pc:#x}")
                regs[rd] = result
        regs["x0"] = bv(0)
        pending.append((path[-1], state))


def contract(runs, assumptions, expected):
    """Check for any differing address, value, call argument or event order.

    Each expected case has its own feasibility query. None denotes a
    deliberately unconstrained value (e.g. a void routine's result).
    """
    import re
    errors = []
    guards = []
    for run in runs:
        actual = run.events
        feasible = "(and true "+" ".join(run.conditions)+")"
        guards.append(feasible)
        valid = []
        for guard_case, events in expected:
            if [e[0] for e in actual] != [e[0] for e in events]:
                continue
            tests = [guard_case]
            for a, e in zip(actual, events, strict=True):
                for value, want in zip(a[1:], e[1:], strict=True):
                    if want is not None:
                        tests.append(f"(= {value} {want})")
            valid.append(f"(and {' '.join(tests)})")
        errors.append(f"(and {feasible} (not (or false {' '.join(valid)})))")
    if not errors or not expected:
        raise ValueError("missing paths or specification")
    errors.append(f"(not (or {' '.join(guards)}))")
    body = [f"(assert {a})" for a in assumptions]
    for cond, _ in expected:
        body += ["(push 1)", f"(assert {cond})", "(check-sat)", "(pop 1)"]
    body += [f"(assert (or {' '.join(errors)}))", "(check-sat)"]
    names = sorted(set(re.findall(r"\b(?:field\d+|in\d+|result\d+|read\d+|clobber\d+_x\d+)\b", " ".join(body))))
    decl = [f"(declare-const {s} (_ BitVec 32))" for s in names]
    return "\n".join(["(set-logic QF_BV)", *decl, *body])+"\n"
