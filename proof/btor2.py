#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""BTOR2, as Yosys's `write_btor` writes it, to the word-level circuit of AnTT's proved bit-blaster (sat.Sat.Circuit.Node).

TRUSTED: a theorem is about the circuit that comes out of `convert`. `btor2.py NET.btor [N]` tests it: N random valuations, every node
against `Netlist.eval`, which follows the BTOR2 operators directly.

The circuit is one clock: inputs and registers (BTOR2 states) are both circuit inputs, and a register's next value is a node. Nodes are
numbered in the file's order. Operators outside Circuit's set are rewritten into it. Refused: a product of two variables, udiv, urem, sra,
arrays. A state without `next` is free on every clock in BTOR2; whoever uses `convert` must treat it so (cnet.py makes it an input).
"""
import random, sys

UNARY = {"not", "redor", "redand", "redxor", "neg", "inc", "dec"}
BINARY = {"and", "or", "xor", "nand", "nor", "xnor", "add", "sub", "mul", "udiv", "urem", "eq", "neq",
          "ult", "ulte", "ugt", "ugte", "slt", "slte", "sgt", "sgte", "sll", "srl", "concat", "implies", "iff"}


class Netlist:
    def __init__(self, text):
        self.sorts = {}      # id -> ("bv", w) | ("array", idx_sort, elem_sort)
        self.nodes = {}      # id -> (op, sort, args, extra)
        self.inputs = []     # (id, name)
        self.states = []     # (id, name)
        self.outputs = []    # (node id, name)
        self.init = {}       # state id -> node id
        self.next = {}       # state id -> node id
        for line in text.splitlines():
            line = line.split(";", 1)[0].strip()
            if not line:
                continue
            t = line.split()
            nid, op = int(t[0]), t[1]
            if op == "sort":
                self.sorts[nid] = ("bv", int(t[3])) if t[2] == "bitvec" else ("array", int(t[3]), int(t[4]))
            elif op in ("input", "state"):
                name = t[3] if len(t) > 3 else f"{op}{nid}"
                (self.inputs if op == "input" else self.states).append((nid, name))
                self.nodes[nid] = (op, int(t[2]), [], None)
            elif op in ("const", "constd", "consth", "zero", "one", "ones"):
                s = int(t[2]); w = self.sorts[s][1]
                v = {"const": lambda: int(t[3], 2), "constd": lambda: int(t[3]) % (1 << w),
                     "consth": lambda: int(t[3], 16), "zero": lambda: 0, "one": lambda: 1,
                     "ones": lambda: (1 << w) - 1}[op]()
                self.nodes[nid] = ("const", s, [], v)
            elif op == "init":
                self.init[int(t[3])] = int(t[4])
            elif op == "next":
                self.next[int(t[3])] = int(t[4])
            elif op == "output":
                self.outputs.append((int(t[2]), t[3] if len(t) > 3 else f"out{nid}"))
            elif op in ("bad", "constraint", "fair", "justice"):
                pass
            elif op == "slice":
                self.nodes[nid] = ("slice", int(t[2]), [int(t[3])], (int(t[4]), int(t[5])))
            elif op in ("uext", "sext"):
                self.nodes[nid] = (op, int(t[2]), [int(t[3])], int(t[4]))
            elif op in UNARY:
                self.nodes[nid] = (op, int(t[2]), [int(t[3])], None)
            elif op in BINARY:
                self.nodes[nid] = (op, int(t[2]), [int(t[3]), int(t[4])], None)
            elif op in ("ite", "write"):
                self.nodes[nid] = (op, int(t[2]), [int(t[3]), int(t[4]), int(t[5])], None)
            elif op == "read":
                self.nodes[nid] = (op, int(t[2]), [int(t[3]), int(t[4])], None)
            else:
                raise SystemExit(f"btor2: unsupported BTOR2 operator {op!r} (node {nid})")

    def width(self, nid):
        s = self.sorts[self.nodes[nid][1]]
        return s[1] if s[0] == "bv" else None

    # ---- an interpreter, to test `convert` against
    def eval(self, nid, st, inp, memo):
        if nid in memo:
            return memo[nid]
        op, s, a, x = self.nodes[nid]
        w = self.width(nid)
        m = (1 << w) - 1 if w else None
        A = [self.eval(i, st, inp, memo) for i in a]
        aw = [self.width(i) for i in a]
        if op == "input":
            v = inp[nid] & m
        elif op == "state":
            v = st[nid] & m
        elif op == "const":
            v = x
        elif op == "slice":
            v = (A[0] >> x[1]) & m
        elif op == "uext":
            v = A[0]
        elif op == "sext":
            v = A[0] | (m ^ ((1 << aw[0]) - 1) if A[0] >> (aw[0] - 1) & 1 else 0)
        elif op == "not":
            v = A[0] ^ m
        elif op == "redor":
            v = int(A[0] != 0)
        elif op == "redand":
            v = int(A[0] == (1 << aw[0]) - 1)
        elif op == "redxor":
            v = bin(A[0]).count("1") & 1
        elif op == "and":
            v = A[0] & A[1]
        elif op == "or":
            v = A[0] | A[1]
        elif op == "xor":
            v = A[0] ^ A[1]
        elif op == "add":
            v = (A[0] + A[1]) & m
        elif op == "sub":
            v = (A[0] - A[1]) & m
        elif op == "mul":
            v = (A[0] * A[1]) & m
        elif op == "eq":
            v = int(A[0] == A[1])
        elif op == "neq":
            v = int(A[0] != A[1])
        elif op == "ult":
            v = int(A[0] < A[1])
        elif op in ("slt", "slte", "sgt", "sgte"):
            h = 1 << (aw[0] - 1)
            x0, x1 = A[0] ^ h, A[1] ^ h
            v = int({"slt": x0 < x1, "slte": x0 <= x1, "sgt": x0 > x1, "sgte": x0 >= x1}[op])
        elif op == "ugt":
            v = int(A[0] > A[1])
        elif op == "ugte":
            v = int(A[0] >= A[1])
        elif op == "ulte":
            v = int(A[0] <= A[1])
        elif op == "sll":
            v = (A[0] << A[1]) & m
        elif op == "srl":
            v = A[0] >> A[1]
        elif op == "concat":
            v = (A[0] << aw[1]) | A[1]
        elif op == "ite":
            v = A[1] if A[0] else A[2]
        else:
            raise SystemExit(f"btor2: no interpreter rule for {op!r}")
        memo[nid] = v
        return v


class Circuit:
    def __init__(self):
        self.nodes = []          # (op, args...) as in sat.Sat.Circuit, widths explicit
        self.width = []
        self.n_inputs = 0

    def add(self, w, *node):
        self.nodes.append(node); self.width.append(w); return len(self.nodes) - 1

    def const(self, w, v): return self.add(w, "const", w, v % (1 << w))

    def text(self):
        return "[ " + ", ".join(" ".join(str(x) for x in n) for n in self.nodes) + " ]"

    # the same meaning as sat.Sat.Circuit.nval
    def eval(self, xs):
        e = []
        for n, w in zip(self.nodes, self.width):
            op, *a = n
            if op == "input": v = xs[a[1]] % (1 << a[0])
            elif op == "const": v = a[1] % (1 << a[0])
            elif op == "bnot": v = (1 << a[0]) - 1 - e[a[1]] % (1 << a[0])
            elif op == "band": v = e[a[1]] & e[a[2]]
            elif op == "bor": v = e[a[1]] | e[a[2]]
            elif op == "bxor": v = e[a[1]] ^ e[a[2]]
            elif op == "ite": v = e[a[3]] if e[a[1]] == 0 else e[a[2]]
            elif op == "slice": v = e[a[0]] >> a[2] & ((1 << (a[1] + 1 - a[2])) - 1)
            elif op == "concat": v = (e[a[1]] << a[0]) | (e[a[2]] % (1 << a[0]))
            elif op == "eq": v = int(e[a[1]] == e[a[2]])
            elif op == "ult": v = int(e[a[1]] < e[a[2]])
            elif op == "add": v = (e[a[1]] + e[a[2]]) % (1 << a[0])
            elif op == "sub": v = (e[a[1]] + (1 << a[0]) - e[a[2]]) % (1 << a[0])
            else: raise ValueError(op)
            e.append(v)
        return e


def constof(nl, nid):
    """The value of a node with no input or state below it (a constant, or uext/concat of constants), else None."""
    op, _, a, x = nl.nodes[nid]
    if op in ("input", "state"): return None
    if any(constof(nl, i) is None for i in a): return None
    return nl.eval(nid, {}, {}, {})


def cshift(c, op, w, a, k):
    if k >= w: return c.const(w, 0)
    if k == 0: return a
    if op == "srl": return c.add(w, "concat", w - k, c.const(k, 0), c.add(w - k, "slice", a, w - 1, k))
    return c.add(w, "concat", k, c.add(w - k, "slice", a, w - 1 - k, 0), c.const(k, 0))


def convert(nl, c=None):
    """Add the nodes of one clock to c: (c, BTOR2 id -> node, [(kind, id, name, width, input number)])."""
    c = c or Circuit(); ix = {}; inputs = []
    W = nl.width
    for nid in sorted(nl.nodes):
        op, s, a, x = nl.nodes[nid]
        if nl.sorts[s][0] != "bv":
            raise SystemExit(f"btor2: arrays are not supported (node {nid})")
        w = W(nid); A = [ix.get(i) for i in a]; aw = [W(i) for i in a]
        def bn(w1, n): return c.add(w1, "bnot", w1, n)
        if op in ("input", "state"):
            k = c.n_inputs; c.n_inputs += 1; inputs.append((op, nid, dict(nl.inputs + nl.states).get(nid, str(nid)), w, k))
            r = c.add(w, "input", w, k)
        elif op == "const": r = c.const(w, x)
        elif op == "not": r = bn(w, A[0])
        elif op in ("and", "or", "xor"): r = c.add(w, "b" + op, w, A[0], A[1])
        elif op in ("nand", "nor", "xnor"): r = bn(w, c.add(w, "b" + op[1:] if op != "xnor" else "bxor", w, A[0], A[1]))
        elif op == "implies": r = c.add(w, "bor", w, bn(w, A[0]), A[1])
        elif op == "iff": r = bn(w, c.add(w, "bxor", w, A[0], A[1]))
        elif op == "ite": r = c.add(w, "ite", w, A[0], A[1], A[2])
        elif op == "slice": r = c.add(w, "slice", A[0], x[0], x[1])
        elif op == "concat": r = c.add(w, "concat", aw[1], A[0], A[1])
        elif op == "uext":
            r = A[0] if x == 0 else c.add(w, "concat", aw[0], c.const(x, 0), A[0])
        elif op == "sext":
            if x == 0: r = A[0]
            else:
                msb = c.add(1, "slice", A[0], aw[0] - 1, aw[0] - 1)
                hi = c.add(x, "ite", x, msb, c.const(x, -1), c.const(x, 0))
                r = c.add(w, "concat", aw[0], hi, A[0])
        elif op == "eq": r = c.add(1, "eq", aw[0], A[0], A[1])
        elif op == "neq": r = bn(1, c.add(1, "eq", aw[0], A[0], A[1]))
        elif op == "ult": r = c.add(1, "ult", aw[0], A[0], A[1])
        elif op == "ugt": r = c.add(1, "ult", aw[0], A[1], A[0])
        elif op == "ulte": r = bn(1, c.add(1, "ult", aw[0], A[1], A[0]))
        elif op == "ugte": r = bn(1, c.add(1, "ult", aw[0], A[0], A[1]))
        elif op in ("slt", "slte", "sgt", "sgte"):
            h = c.const(aw[0], 1 << (aw[0] - 1))
            p, q = c.add(aw[0], "bxor", aw[0], A[0], h), c.add(aw[0], "bxor", aw[0], A[1], h)
            r = {"slt": lambda: c.add(1, "ult", aw[0], p, q), "sgt": lambda: c.add(1, "ult", aw[0], q, p),
                 "slte": lambda: bn(1, c.add(1, "ult", aw[0], q, p)),
                 "sgte": lambda: bn(1, c.add(1, "ult", aw[0], p, q))}[op]()
        elif op == "redor": r = bn(1, c.add(1, "eq", aw[0], A[0], c.const(aw[0], 0)))
        elif op == "redand": r = c.add(1, "eq", aw[0], A[0], c.const(aw[0], -1))
        elif op == "redxor":
            r = c.add(1, "slice", A[0], 0, 0)
            for i in range(1, aw[0]): r = c.add(1, "bxor", 1, r, c.add(1, "slice", A[0], i, i))
        elif op == "add": r = c.add(w, "add", w, A[0], A[1])
        elif op == "sub": r = c.add(w, "sub", w, A[0], A[1])
        elif op == "neg": r = c.add(w, "sub", w, c.const(w, 0), A[0])
        elif op == "inc": r = c.add(w, "add", w, A[0], c.const(w, 1))
        elif op == "dec": r = c.add(w, "sub", w, A[0], c.const(w, 1))
        elif op in ("sll", "srl") and nl.nodes[a[1]][0] == "const":
            r = cshift(c, op, w, A[0], nl.nodes[a[1]][3])
        elif op == "mul":
            # by a constant only (the blaster has no multiplier): shift-and-add over the constant's digits
            cv = [constof(nl, i) for i in a]
            if cv[1] is None and cv[0] is not None: cv.reverse(); A.reverse()
            if cv[1] is None: raise SystemExit(f"btor2: mul of two variables is not supported (node {nid})")
            r = None
            for i in range(w):
                if cv[1] >> i & 1:
                    t = cshift(c, "sll", w, A[0], i)
                    r = t if r is None else c.add(w, "add", w, r, t)
            if r is None: r = c.const(w, 0)
        elif op in ("sll", "srl"):
            # by a variable amount: a barrel of constant shifts, one per digit of the amount (shifts compose, and
            # any total of w or more empties the word, as BTOR2's shift does)
            r = A[0]
            for i in range(aw[1]):
                bit = c.add(1, "slice", A[1], i, i)
                r = c.add(w, "ite", w, bit, cshift(c, op, w, r, 1 << i), r)
        else:
            raise SystemExit(f"btor2: unsupported operator {op!r} (node {nid})")
        ix[nid] = r
    return c, ix, inputs


def main():
    nl = Netlist(open(sys.argv[1]).read()); n = int((sys.argv[2:] or [200])[0]); c, ix, inputs = convert(nl); rnd = random.Random(1)
    for t in range(n):
        xs = [rnd.choice((rnd.getrandbits(w), 0, (1 << w) - 1)) for (_, _, _, w, _) in inputs]
        val = {kind: {nid: xs[k] for (kd, nid, _, _, k) in inputs if kd == kind} for kind in ("state", "input")}; memo = {}; got = c.eval(xs)
        bad = [nid for nid in ix if nl.eval(nid, val["state"], val["input"], memo) != got[ix[nid]]]
        if bad: raise SystemExit(f"btor2: circuit and interpreter disagree at nodes {bad[:5]}, valuation {t}")
    print(f"{n} valuations: circuit = interpreter at all {len(ix)} nodes")


if __name__ == "__main__": main()
