# SPDX-License-Identifier: MIT
"""The core's netlist (Yosys BTOR2) as circuit nodes, for one clock, and quick induction queries over it.

TRUSTED: `Core`, which hands the nodes of btor2.convert to AnTT under the names of the netlist's wires and registers, and makes an input of
every undefined value. The rest is not: a Python copy of the blaster, CaDiCaL and a readable counterexample, for finding invariants.
"""
import os, re, subprocess, sys, tempfile
sys.setrecursionlimit(100000)
from btor2 import Circuit, Netlist, convert

ARGS = {"input": (), "const": (), "bnot": (1,), "band": (1, 2), "bor": (1, 2), "bxor": (1, 2), "ite": (1, 2, 3), "slice": (0,),
        "concat": (1, 2), "eq": (1, 2), "ult": (1, 2), "add": (1, 2), "sub": (1, 2)}
CADICAL = os.environ.get("CADICAL", "cadical")


class Shared(Circuit):
    """each node once"""
    def __init__(self): super().__init__(); self.seen = {}
    def add(self, w, *node):
        if node not in self.seen: self.seen[node] = super().add(w, *node)
        return self.seen[node]


SAME = {n: "execute_INSTRUCTION" for n in ("_zz_lastStageRegFileWrite_payload_address", "CsrPlugin_selfException_payload_badAddr")}


class Core:
    def __init__(self, path):
        text = open(path).read(); nl = self.nl = Netlist(text)
        # a state without `next` is free on every clock (an x in the Verilog): an input
        free = [s for s in nl.states if s[0] not in nl.next]
        for s in free:
            assert s[0] not in nl.init; nl.states.remove(s); nl.inputs.append((s[0], f"x{s[0]}")); nl.nodes[s[0]] = ("input",) + nl.nodes[s[0]][1:]
        self.free = len(free)
        alias = {}
        for line in text.splitlines():
            t = line.split(";")[0].split()
            if len(t) > 5 and t[1] == "uext" and t[4] == "0": alias.setdefault(int(t[3]), t[5])
            if len(t) > 3 and t[1] == "output": alias.setdefault(int(t[2]), t[3])
        nm = lambda s: s.split(".")[-1] if not re.search(r"regFile\[", s) else "rf" + re.search(r"\[(\d+)\]", s).group(1)
        name = {}
        for i, n in nl.states:
            name[i] = nm(n if not n.startswith("state") else alias.get(i, f"u{i}"))
        # one register, several wires: Yosys names it by one of them, which one depends on the rest of the core
        for i, n in name.items(): name[i] = SAME.get(n, n)
        assert len(set(name.values())) == len(name), sorted(v for v in name.values() if list(name.values()).count(v) > 1)
        self.c, self.ix, self.inputs = convert(nl, Shared())
        self.kof = {nid: k for (_, nid, _, _, k) in self.inputs}
        self.regs = {name[i]: i for i, _ in nl.states}
        self.R = {n: self.ix[i] for n, i in self.regs.items()}
        self.N = {n: self.ix[nl.next[i]] for n, i in self.regs.items()}
        self.I = {n: self.ix[i] for i, n in nl.inputs}
        self.O = {nm(n): self.ix[i] for i, n in nl.outputs}
        self.nwidth = {n: self.c.width[self.R[n]] for n in self.R}; self.ghosts = []
        self.n_core = len(self.c.nodes)

    def ghost(self, name, w):
        """an input the netlist does not have, the same on every clock: a constant the proof is about, whatever it is"""
        k = self.c.n_inputs; self.c.n_inputs += 1; n = self.c.add(w, "input", w, k)
        self.R[name] = self.N[name] = n; self.nwidth[name] = w; self.ghosts.append((name, k, n)); return n

    def cone(self, n, stop=()):
        seen = set(); todo = [n]
        while todo:
            i = todo.pop()
            if i in seen: continue
            seen.add(i)
            if i in stop: continue
            nd = self.c.nodes[i]; todo += [nd[1 + j] for j in ARGS[nd[0]]]
        return seen


# ---- a quick solver query: is `goal` 1 whenever every node of `hyps` is?
class Bits:
    def __init__(self, c):
        self.c, self.nv, self.cl, self.L, self.g = c, 1, [(1,)], {}, {}      # literal 1 is true

    def new(self): self.nv += 1; return self.nv

    def and_(self, a, b):
        if a == -1 or b == -1 or a == -b: return -1
        if a == 1 or a == b: return b
        if b == 1: return a
        k = ("a", *sorted((a, b)))
        if k not in self.g:
            v = self.g[k] = self.new(); self.cl += [(-v, a), (-v, b), (v, -a, -b)]
        return self.g[k]

    def xor(self, a, b):
        s = 1
        if a < 0: a, s = -a, -s
        if b < 0: b, s = -b, -s
        if a == b: return -s
        if a == 1: return -s * b
        if b == 1: return -s * a
        k = ("x", *sorted((a, b)))
        if k not in self.g:
            v = self.g[k] = self.new(); self.cl += [(-v, a, b), (-v, -a, -b), (v, -a, b), (v, a, -b)]
        return s * self.g[k]

    def mux(self, c, a, b):
        if c == 1 or a == b: return a
        if c == -1: return b
        if c < 0: return self.mux(-c, b, a)
        if a == 1: return -self.and_(-c, -b)
        if a == -1: return self.and_(-c, b)
        if b == 1: return -self.and_(c, -a)
        if b == -1: return self.and_(c, a)
        k = ("m", c, a, b)
        if k not in self.g:
            v = self.g[k] = self.new(); self.cl += [(-v, -c, a), (-v, c, b), (v, -c, -a), (v, c, -b)]
        return self.g[k]

    def word(self, n):
        for i in sorted(self.cone(n)):
            if i not in self.L: self.L[i] = self.one(i)
        return self.L[n]

    def cone(self, n):
        seen = set(); todo = [n]
        while todo:
            i = todo.pop()
            if i in seen or i in self.L: continue
            seen.add(i); nd = self.c.nodes[i]; todo += [nd[1 + j] for j in ARGS[nd[0]]]
        return seen

    def one(self, i):
        op, *q = self.c.nodes[i]; L = self.L
        if op == "input": return [self.new() for _ in range(q[0])]
        if op == "const": return [1 if q[1] >> j & 1 else -1 for j in range(q[0])]
        if op == "bnot": return [-l for l in L[q[1]]]
        if op == "band": return [self.and_(x, y) for x, y in zip(L[q[1]], L[q[2]])]
        if op == "bor": return [-self.and_(-x, -y) for x, y in zip(L[q[1]], L[q[2]])]
        if op == "bxor": return [self.xor(x, y) for x, y in zip(L[q[1]], L[q[2]])]
        if op == "ite": return [self.mux(L[q[1]][0], x, y) for x, y in zip(L[q[2]], L[q[3]])]
        if op == "slice": return L[q[0]][q[2]:q[1] + 1]
        if op == "concat": return L[q[2]] + L[q[1]]
        if op == "eq":
            r = 1
            for x, y in zip(L[q[1]], L[q[2]]): r = self.and_(r, -self.xor(x, y))
            return [r]
        if op == "ult":
            r = -1
            for x, y in zip(L[q[1]], L[q[2]]): r = self.mux(self.xor(x, y), y, r)
            return [r]
        cy = -1 if op == "add" else 1; o = []
        for x, y in zip(L[q[1]], [v if op == "add" else -v for v in L[q[2]]]):
            t = self.xor(x, y); o.append(self.xor(t, cy)); cy = self.mux(t, cy, x)
        return o


def holds(c, hyps, goal, timeout=600):
    """None if it holds, else the values of the circuit's nodes in a counterexample"""
    b = Bits(c); hs = [b.word(h)[0] for h in hyps]; g = b.word(goal)[0]
    cl = b.cl + [(h,) for h in hs] + [(-g,)]
    with tempfile.NamedTemporaryFile("w", suffix=".cnf", delete=False) as f:
        f.write(f"p cnf {b.nv} {len(cl)}\n"); f.writelines(" ".join(map(str, x)) + " 0\n" for x in cl)
    r = subprocess.run([CADICAL, "-q", "-t", str(timeout), f.name], capture_output=True, text=True); os.unlink(f.name)
    if "s UNSATISFIABLE" in r.stdout: return None
    if "s SATISFIABLE" not in r.stdout: return "timeout"
    val = {}
    for l in r.stdout.splitlines():
        if l.startswith("v "):
            for x in l.split()[1:]: x = int(x); val[abs(x)] = x > 0
    xs = [0] * c.n_inputs
    for i, L in b.L.items():
        nd = c.nodes[i]
        if nd[0] == "input": xs[nd[2]] = sum(1 << j for j, l in enumerate(L) if val.get(abs(l), False) == (l > 0))
    return c.eval(xs)
