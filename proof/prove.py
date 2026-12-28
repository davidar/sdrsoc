#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""The core's invariants and one-clock facts (spec_nodes.py), each proved in AnTT by a certificate of its own (src/Cut.antt).
    prove.py NET.btor OUT [--only NAME ...] [--search]
Writes OUT/src: Net.antt (the netlist), Clauses.antt (what is claimed), G_*.antt (one theorem each) ; OUT/goals.json (sizes). --search: the
solver only.
TRUSTED: the text of Net.antt (in `main`), and `table`, `before`, `on` in Regs.antt, because the theorem's statement is in terms of them. Nothing else: AnTT computes the
clauses of every circuit itself and checks every certificate against them.
"""
import argparse, json, os, subprocess, sys, tempfile, time
from cnet import ARGS, CADICAL, Core
import spec_nodes as S
sys.set_int_max_str_digits(0)
A1 = S.ARGS1


def lit(x): return 2 * abs(x) + (x < 0)             # a literal of sat.Sat.Cnf
def pack(xs):
    """one certificate step as one number, 32 digits an entry (sat.Sat.Lrat.unpack)"""
    v = 0
    for x in reversed(xs):
        assert 0 <= x < 1 << 32
        v = v << 32 | x
    return v


class Blast:
    """sat.Sat.Circuit.blast and .Seq.goal_imp once more, for the solver: the same variables, the same order of clauses"""
    def __init__(self, nodes):
        self.nv = 1; self.gs = []; L = self.L = []
        g = self.gate
        for op, *q in nodes:
            if op == "input": r = [g("in") for _ in range(q[0])]
            elif op == "const": r = [g(q[1] >> i & 1) for i in range(q[0])]
            elif op == "bnot": r = [-l for l in L[q[1]]]
            elif op in ("band", "bor", "bxor"): r = [g(op, x, y) for x, y in zip(L[q[1]], L[q[2]])]
            elif op == "ite": r = [g("mux", L[q[1]][0], x, y) for x, y in zip(L[q[2]], L[q[3]])]
            elif op == "slice": r = L[q[0]][q[2]:q[1] + 1]
            elif op == "concat": r = L[q[2]] + L[q[1]]
            elif op == "eq":
                a = g(1)
                for x, y in zip(L[q[1]], L[q[2]]): t = g("bxor", x, y); a = g("band", -t, a)
                r = [a]
            elif op == "ult":
                a = g(0)
                for x, y in zip(L[q[1]], L[q[2]]): t = g("bxor", x, y); a = g("mux", t, y, a)
                r = [a]
            else:
                cy = g(0 if op == "add" else 1); r = []
                for x, y in zip(L[q[1]], L[q[2]] if op == "add" else [-l for l in L[q[2]]]):
                    t = g("bxor", x, y); r.append(g("bxor", t, cy)); cy = g("mux", t, cy, x)
            L.append(r)

    def gate(self, k, a=0, b=0, c=0):
        P = self.nv; self.nv += 1
        self.gs.append({"in": (), 1: ((P,),), 0: ((-P,),), "band": ((-P, a), (-P, b), (P, -a, -b)), "bor": ((P, -a), (P, -b), (-P, a, b)),
                        "bxor": ((-P, a, b), (-P, -a, -b), (P, -a, b), (P, a, -b)), "mux": ((-P, -a, b), (-P, a, c), (P, -a, -b), (P, a, -c))}[k])
        return P

    def goal(self, hs, p): return [c for g in reversed(self.gs) for c in g] + [(self.L[h][0],) for h in hs] + [(-self.L[p][0],)]


def small(net, V, g, hs):
    """Cut.small: the netlist nodes that the clauses' signals need, the clause to prove, the clauses to use. A clause: (at, nodes)"""
    seen = set(); todo = [V[at][q[1]] for at, ns in [g] + hs for op, *q in ns if op == "input"]
    while todo:
        i = todo.pop()
        if i not in seen: seen.add(i); nd = net[i]; todo += [nd[j] for j in A1[nd[0]]]
    order = sorted(seen); T = {i: j + 1 for j, i in enumerate(order)}
    out = [(net[i][0], *(T[x] - 1 if j + 1 in A1[net[i][0]] else x for j, x in enumerate(net[i][1:]))) for i in order]; tops = []
    for at, ns in [g] + hs:
        b = len(out)
        for nd in ns:
            out.append(("slice", T[V[at][nd[2]]] - 1, nd[1] - 1, 0) if nd[0] == "input" else (nd[0], *(b + x if j + 1 in A1[nd[0]] else x for j, x in enumerate(nd[1:]))))
        tops.append(len(out) - 1)
    return T, out, tops[0], tops[1:]


def refute(net, V, g, hs, limit=300):
    T, ns, p, ids = small(net, V, g, hs); b = Blast(ns); cl = b.goal(ids, p)
    d = tempfile.mkdtemp(); f = d + "/x.cnf"
    with open(f, "w") as h: h.write(f"p cnf {b.nv - 1} {len(cl)}\n"); h.writelines(" ".join(map(str, c)) + " 0\n" for c in cl)
    t = time.time(); r = subprocess.run([CADICAL, "-q", "-t", str(limit), "--lrat", "--no-binary", f, f + ".l"], capture_output=True, text=True); t = time.time() - t
    if r.returncode not in (0, 10, 20): sys.exit(f"{CADICAL} failed ({r.returncode}): {r.stderr.strip()[-300:]}")       # unknown, satisfiable, unsatisfiable
    if "s UNSATISFIABLE" not in r.stdout:
        os.system(f"rm -r {d}"); return None, r.stdout[:20].strip()
    st = {}; last = None; order = []
    for l in open(f + ".l"):
        q = l.split()
        if q[1] == "d": continue
        z = q.index("0", 1); st[int(q[0])] = ([int(x) for x in q[1:z]], [int(x) for x in q[z + 1:-1]]); order.append(int(q[0]))
        if z == 1: last = int(q[0]); break
    os.system(f"rm -r {d}"); seen = set(); todo = [last]
    while todo:
        i = todo.pop()
        if i not in seen:
            seen.add(i)
            if i in st: todo += st[i][1]
    nh = len(hs); used = [i for i in range(nh) if len(cl) - nh + i in seen]
    num = {}; steps = []
    for i in order:
        if i in seen: num[i] = len(cl) + 1 + len(num); steps.append((num[i], st[i][0], [num.get(h, h) for h in st[i][1]]))
    return (T, steps, used), dict(nodes=len(ns), vars=b.nv - 1, clauses=len(cl), steps=len(steps), hints=sum(len(s[2]) for s in steps), solve_s=round(t, 2))


def forget(steps):
    """the certificate with every step forgotten after its last use"""
    last = {}
    for i, (n, _, hs) in enumerate(steps):
        for h in hs: last[h] = i
    out = []; own = {n for n, *_ in steps}
    for i, (n, ls, hs) in enumerate(steps):
        out.append([0, n, len(ls)] + [lit(x) for x in ls] + hs); dead = sorted({h for h in hs if h in own and last[h] == i})
        if dead: out.append([1] + dead)
    return out


def num(tab, bits=16): return sum(v << bits * k for k, v in tab.items())
def lst(ns): return "[ " + ", ".join(" ".join(map(str, n)) for n in ns) + " ]"
OPS = "add, band, bnot, bor, bxor, concat, const, eq, input, ite, slice, sub, ult"


GIVEN = "exp_l", "exp_u"          # true by the choice of the constants, on every clock


def claims(core):
    """name -> (kind, clause, clauses it may use); and the clause texts"""
    for n, w in S.GHOSTS: core.ghost(n, w)
    st = S.Obs(core, True); C = {n: st.circuit(f(st.reg)) for n, f in S.clauses(st).items()}
    wi = S.Obs(core, False); W = {n: wi.circuit(x) for n, x in S.facts(wi).items()}
    W["bus"] = wi.circuit(S.constraint(wi)); W["rst_low"] = wi.circuit(wi.no(wi.inp("reset"))); W["rst_high"] = wi.circuit(wi.inp("reset")); W["start"] = wi.circuit(S.start(wi))
    now = [("now", n) for n in C if n not in GIVEN]; env = [("now", n) for n in GIVEN] + [("wire", "rst_low"), ("wire", "bus")]; G = {}
    for n in C:
        if n in GIVEN: continue
        G["r_" + n] = (("then", n), [("wire", "rst_high")]); G["s_" + n] = (("then", n), now + env)
    for n in W:
        if n == "start": G["f_start"] = (("wire", n), [("wire", "rst_high")])
        elif n not in ("bus", "rst_low", "rst_high"): G["f_" + n] = (("wire", n), now + env)
    return C, W, G, wi


def steps_module(core, C, W, G, sizes, term, kof):
    """Steps.antt: the certificates' theorems as one induction over clocks. Nothing here is trusted either"""
    inv = [n for n in C if n not in GIVEN]; giv = [("now", n) for n in GIVEN] + [("wire", "rst_low"), ("wire", "bus")]; fac = [n for n in W if n not in ("bus", "rst_low", "rst_high", "start")]
    g0 = min(kof(n) for n, _ in S.GHOSTS); kind = {n: "now" for n in C} | {n: "wire" for n in W}
    src = lambda n: f"i.h_{n}" if n in inv else f"g.g_{n}"
    def uses(goal, get=src):
        us = sizes[goal]["uses"]; r = "allv-nil E"
        for j in range(len(us) - 1, -1, -1):
            rest = ", ".join(term[kind[m]](m) for m in us[j + 1:]); r = f"allv-cons E ({term[kind[us[j]]](us[j])}) {'[ ' + rest + ' ]' if rest else '[]'} {get(us[j])} ({r})"
        return r
    o = f"""-- Generated by prove.py. The invariants hold after every clock, and with them the facts of every clock.
from Prim.Native.Nat use suc, zero, ℕ
from native.Bool use leb
from std.Bool use true
from std.List use List, [], ◌∷◌, ◌++◌
from std.Path use refl, ◌≡◌, ◌∙◌
from sat.Sat.Circuit use eval
from sat.Sat.Seq use Reg, Sys, isreg, mix, nlen, next as step, rnx, run
from core.Clauses use {', '.join(['c_' + n for n in C] + ['f_' + n for n in W] + ['next', 'now', 'wire'])}
from core.Cut use allv-cons, allv-nil, val
from core.Net use NX, V, consts, chip, net, regs
from core.Shift use inputs, isinput, shift-val, state
from core.Sim use below, nth, sys, wf
""" + "".join(f"use core.G_{n}\n" for n in G)
    o += "\n-- before a clock\npub record Inv (E : ℕ → ℕ) : Type 0 where\n" + "".join(f"  pub h_{n} : val E (now c_{n}) ≡ 1\n" for n in inv)
    o += "\n-- after it\npub record After (E : ℕ → ℕ) : Type 0 where\n" + "".join(f"  pub a_{n} : val E (next c_{n}) ≡ 1\n" for n in inv)
    o += "\n-- what a clock is given: reset is low, the bus answers the read of the chosen address with its word, the constants are what they should be\npub record Given (E : ℕ → ℕ) : Type 0 where\n" + "".join(f"  pub g_{n} : val E ({term[k](n)}) ≡ 1\n" for k, n in giv)
    o += "\n-- what is so on a clock\npub record Facts (E : ℕ → ℕ) : Type 0 where\n" + "".join(f"  pub o_{n} : val E (wire f_{n}) ≡ 1\n" for n in fac)
    J = "\n    ; "
    o += f"""
pub first : (xs : ℕ → ℕ) → val (eval net xs) (wire f_rst_high) ≡ 1 → After (eval net xs)
first xs r = let E : ℕ → ℕ = eval net xs in record
    {{ {J.join(f"a_{n} = G_r_{n}.it xs ({uses('r_' + n, lambda m: 'r')})" for n in inv)} }}

pub start : (xs : ℕ → ℕ) → val (eval net xs) (wire f_rst_high) ≡ 1 → val (eval net xs) (wire f_start) ≡ 1
start xs r = let E : ℕ → ℕ = eval net xs in G_f_start.it xs ({uses('f_start', lambda m: 'r')})

pub kept : (xs : ℕ → ℕ) → Inv (eval net xs) → Given (eval net xs) → After (eval net xs)
kept xs i g = let E : ℕ → ℕ = eval net xs in record
    {{ {J.join(f"a_{n} = G_s_{n}.it xs ({uses('s_' + n)})" for n in inv)} }}

pub facts : (xs : ℕ → ℕ) → Inv (eval net xs) → Given (eval net xs) → Facts (eval net xs)
facts xs i g = let E : ℕ → ℕ = eval net xs in record
    {{ {J.join(f"o_{n} = G_f_{n}.it xs ({uses('f_' + n)})" for n in fac)} }}

-- inputs from here on are the constants
abbrev pub G0 : ℕ
G0 = {g0}
abbrev pub N : Sys
N = sys net regs 0 0

pub net-wf : wf 0 net ≡ true
unfolding net chip consts wf below
net-wf = refl

pub shift : (τ x x' : ℕ → ℕ) → ((k : ℕ) → leb G0 k ≡ true → x' k ≡ x k) → After (eval net (mix regs τ x)) → Inv (eval net (mix regs (step N τ x) x'))
unfolding net chip consts regs inputs state isinput nth nlen isreg rnx V NX {' '.join('c_' + n for n in inv)}
shift τ x x' s a = record
    {{ {J.join(f"h_{n} = shift-val net regs V NX G0 0 0 net-wf c_{n} refl τ x x' s ∙ a.a_{n}" for n in inv)} }}

-- the values of the netlist's nodes on clock n of a run
abbrev pub At : (ℕ → ℕ) → (ℕ → ℕ → ℕ) → ℕ → ℕ → ℕ
At σ xs n = eval net (mix regs (run N σ xs n) (xs n))

pub inv : (σ : ℕ → ℕ) (xs : ℕ → ℕ → ℕ) → ((n k : ℕ) → leb G0 k ≡ true → xs (suc n) k ≡ xs n k) → val (At σ xs 0) (wire f_rst_high) ≡ 1
    → ((n : ℕ) → Given (At σ xs (suc n))) → (n : ℕ) → Inv (At σ xs (suc n))
unfolding run
inv σ xs c r g zero = shift σ (xs 0) (xs 1) (c 0) (first (mix regs σ (xs 0)) r)
inv σ xs c r g (suc n) =
    let τ : ℕ → ℕ = run N σ xs (suc n) in
    shift τ (xs (suc n)) (xs (suc (suc n))) (c (suc n)) (kept (mix regs τ (xs (suc n))) (inv σ xs c r g n) (g n))
"""
    return o


def say_module(core, W, wi):
    """Say.antt: every fact of a clock read out, one lemma each: its conditions one by one, its conclusion's parts as a tuple"""
    nn = lambda n: n.strip("_"); c = wi.c; name = {}
    for p, d in (("i", core.I), ("n", core.N), ("v", core.R), ("w", core.O)):
        for n, i in d.items(): name[i] = f"{p}_{nn(n)}"
    used = set()
    def nick(i):
        t, u = wi.names[i]; used.update(u.split()); return t if " " not in t else f"({t})"
    is_no = lambda nd: nd[0] == "ite" and c.nodes[nd[3]] == ("const", 1, 0) and c.nodes[nd[4]] == ("const", 1, 1)
    is_and = lambda i: i not in wi.names and c.nodes[i][0] == "ite" and c.nodes[c.nodes[i][4]] == ("const", 1, 0)
    pw = lambda w: f"2 ^ {w}"
    def T(i):                                                                     # as a condition; Mean.tval
        if i in wi.names: return nick(i)
        op, *q = c.nodes[i]
        if op == "input": return f"(on E Net.{name[q[1]]})" if q[0] == 1 else None
        if op == "const": return "true" if q[1] else "false"
        if op == "ite": return f"(cond {T(q[1])} {T(q[2])} {T(q[3])})"
        if op == "slice": return f"(bit {N(q[0])} {q[2]})"
        if op in ("eq", "ult"): return f"({'eqb' if op == 'eq' else 'ltb'} {N(q[1])} {N(q[2])})"
        raise ValueError(op)
    def N(i):                                                                     # as a number; Mean.wval
        if i in wi.names and c.width[i] > 1: return nick(i)
        op, *q = c.nodes[i]
        if op == "input": return f"(E Net.{name[q[1]]} % {pw(q[0])})"
        if op == "const": return str(q[1] % (1 << q[0]))
        if op == "ite": return f"(cond {T(q[1])} {N(q[2])} {N(q[3])})"
        if op == "slice": return f"({N(q[0])} / {pw(q[2])} % {pw(q[1] + 1 - q[2])})"
        if op == "eq": return f"(cond (eqb {N(q[1])} {N(q[2])}) 1 0)"
        if op == "ult": return f"(cond (ltb {N(q[1])} {N(q[2])}) 1 0)"
        if op == "concat": return f"({N(q[1])} * {pw(q[0])} + {N(q[2])} % {pw(q[0])})"
        if op == "add": return f"(({N(q[1])} + {N(q[2])}) % {pw(q[0])})"
        if op == "sub": return f"(({N(q[1])} + {pw(q[0])} - {N(q[2])}) % {pw(q[0])})"
        if op == "bnot": return f"(bit_not {q[0]} {N(q[1])})"
        return f"({'bit_' + op[1:]} {N(q[1])} {N(q[2])})"
    def spine(i): return [c.nodes[i][2], *spine(c.nodes[i][3])] if is_and(i) else [i]
    def part(i):                                                                  # its proposition, the step from its condition, the step to it
        nd = c.nodes[i]
        if i not in wi.names and nd[0] == "eq": return f"{N(nd[2])} ≡ {N(nd[3])}", "same", None
        if i not in wi.names and is_no(nd): return f"{T(nd[2])} ≡ false", "no", "isnt"
        return f"{T(i)} ≡ true", "", ""
    o = ""; w = {n: x for n, x in S.facts(wi).items()}
    for n, top in w.items():
        if n.startswith("rf") or n in S.UNSAID: continue
        nd = c.nodes[top]; hs, con = (spine(nd[2]), nd[3]) if nd[0] == "ite" and c.nodes[nd[4]] == ("const", 1, 1) and c.nodes[nd[3]] != ("const", 1, 0) else ([], top)
        used.clear(); H = []
        for h in hs:
            hd = c.nodes[h]
            H.append((f"{T(hd[2])} ≡ false", "isnt") if h not in wi.names and is_no(hd) else (f"{T(h)} ≡ true", ""))
        v = [f"h{j}" for j in range(len(H))]; arg = [f"({k} {x})" if k else x for (_, k), x in zip(H, v)]; b = arg[-1] if arg else ""
        for a in reversed(arg[:-1]): b = f"(both {a} {b})"
        cs = [part(i)[:2] for i in spine(con)]; r = f"(said-of E (Clauses.wire Clauses.f_{n}) f.o_{n})"; r = f"(mp {r} {b})" if H else r
        sp = [con]                                                                # the conclusion's tails: r0 all of it, r1 without its first part, ...
        while is_and(sp[-1]): sp.append(c.nodes[sp[-1]][3])
        m = len(cs); lets = "".join(f"let r{j} : {T(x)} ≡ true = {r if j == 0 else f'snd r{j - 1}'} in " for j, x in enumerate(sp))
        items = [f"{k} (fst r{j})" if k and j < m - 1 else f"fst r{j}" if j < m - 1 else f"{k} r{j}".strip() for j, (_, k) in enumerate(cs)]
        ty = " × (".join(p for p, _ in cs) + ")" * (m - 1)
        body = f"{cs[0][1]} {r}" if m == 1 else f"{lets}({', ('.join(items)}{')' * m}"
        o += f"pub {n.replace('_', '-')} : (E : ℕ → ℕ) → Facts E{''.join(' → ' + p for p, _ in H)} → {ty}\nunfolding reader Clauses.f_{n}{''.join(' ' + u for u in sorted(used))}\n{n.replace('_', '-')} E f{''.join(' ' + x for x in v)} = {body}\n"
    return f"""-- Generated by prove.py. The facts of one clock in the names of Alu.antt, one lemma each: the conditions, then what holds.
from Prim.Native.Nat use bit_and, bit_or, bit_xor, ℕ, ◌%◌, ◌*◌, ◌+◌, ◌-◌, ◌/◌, ◌^◌
from native.Bits use bit_not
from native.Bool use eqb, ltb
from std.Bool use Bool, cond, false, true
from std.Path use ◌≡◌
from core.Base use bit
from core.Alu use {S.SAYS}
use core.Clauses
from core.Cond use both, fst, isnt, mp, no, same, snd
from core.Mean use reader, said-of
use core.Net
from core.Regs use before, dest, on, table, value, writes
from core.Rv32 use csr, f3, opc, rs1, rs2
from core.Steps use Facts

""" + o


def regs_module(core, term):
    """Regs.antt: the register file as a table, and what one clock does to it; every register on the next clock"""
    nn = lambda n: n.strip("_"); st = [n for n in core.R if not n.startswith("mem")]; w = core.nwidth
    o = f"""-- Generated by prove.py. The register file as one function, one clock of it, and every register's value on the next clock.
from Prim.Native.Nat use suc, zero, ℕ, ◌%◌, ◌+◌, ◌/◌, ◌^◌
from native.Bool use eqb, leb, ltb
from std.Bool use Bool, cond, false, true
from std.List use List, [], ◌∷◌
from std.Path use refl, ◌≡◌, ◌∙◌
from sat.Sat.Circuit use eval
from sat.Sat.Seq use isreg, mix, nlen, next as step, rnx
from core.Clauses use {', '.join(f'f_rf{i}' for i in range(32))}, wire
from core.Mean use reader, said-of
from core.Net use {', '.join(['v_' + nn(n) for n in st] + ['n_' + nn(n) for n in st] + ['w_execute_arbitration_isFiring', 'w_lastStageRegFileWrite_payload_data', 'k_' + ', k_'.join(nn(n) for n in st), 'NX', 'V', 'consts', 'chip', 'net', 'regs'])}
from core.Shift use isinput, later, state
from core.Sim use nth
from core.Steps use Facts, G0, N, net-wf

unfoldable pub table : (ℕ → ℕ) → List ℕ → ℕ → ℕ → ℕ
table E [] j i = 0
table E (v ∷ vs) j i = cond (eqb i j) (E v % 2 ^ 32) (table E vs (suc j) i)
unfoldable pub before : List ℕ
before = [ {', '.join(f'v_rf{i}' for i in range(32))} ]
unfoldable pub after : List ℕ
after = [ {', '.join(f'n_rf{i}' for i in range(32))} ]

-- a retiring instruction that writes: whether, where, what
abbrev pub on : (ℕ → ℕ) → ℕ → Bool
on E v = eqb (E v % 2) 1
abbrev pub writes : (ℕ → ℕ) → Bool
writes E = cond (on E w_execute_arbitration_isFiring) (on E v_zz_lastStageRegFileWrite_valid) false
abbrev pub dest : (ℕ → ℕ) → ℕ
dest E = E v_execute_INSTRUCTION % 2 ^ 32 / 2 ^ 7 % 2 ^ 5
abbrev pub value : (ℕ → ℕ) → ℕ
value E = E w_lastStageRegFileWrite_payload_data % 2 ^ 32

abbrev Wrote : (ℕ → ℕ) → List ℕ → List ℕ → ℕ → ℕ → Type 0
Wrote E vs ns j i = leb j i ≡ true → table E ns j i ≡ cond (cond (writes E) (eqb (dest E) i) false) (value E) (table E vs j i)

one : (E : ℕ → ℕ) (v n : ℕ) (vs ns : List ℕ) (j i : ℕ) → eqb (E n % 2 ^ 32) (cond (cond (writes E) (eqb (dest E) j) false) (value E) (E v % 2 ^ 32)) ≡ true
    → Wrote E vs ns (suc j) i → Wrote E (v ∷ vs) (n ∷ ns) j i
unfolding table
one E v n vs ns j i h r = put (E n % 2 ^ 32) (E v % 2 ^ 32) (table E vs (suc j) i) (table E ns (suc j) i) (dest E) (value E) (writes E) i j h r

none : (E : ℕ → ℕ) (i : ℕ) → Wrote E [] [] 32 i
unfolding table
none E i h = end (dest E) (value E) (writes E) i (grind) h

pub rf-next : (E : ℕ → ℕ) → Facts E → (i : ℕ) → eqb i 0 ≡ false
    → table E after 0 i ≡ cond (cond (writes E) (eqb (dest E) i) false) (value E) (table E before 0 i)
unfolding reader before after {' '.join(f'f_rf{i}' for i in range(32))}
rf-next E f i nz = zeroth E v_rf0 n_rf0 [ {', '.join(f'v_rf{i}' for i in range(1, 32))} ] [ {', '.join(f'n_rf{i}' for i in range(1, 32))} ] i nz (
"""
    vs = lambda i: "[ " + ", ".join(f"v_rf{j}" for j in range(i, 32)) + " ]" if i < 32 else "[]"
    for i in range(1, 32): o += f"    one E v_rf{i} n_rf{i} {vs(i + 1)} {vs(i + 1).replace('v_', 'n_')} {i} i (said-of E (wire f_rf{i}) f.o_rf{i}) (\n"
    o += "    none E i" + ")" * 32 + "\n"
    helpers = """put : (n v tv tn rd d : ℕ) (w : Bool) (i j : ℕ) → eqb n (cond (cond w (eqb rd j) false) d v) ≡ true
    → (leb (suc j) i ≡ true → tn ≡ cond (cond w (eqb rd i) false) d tv) → leb j i ≡ true
    → cond (eqb i j) n tn ≡ cond (cond w (eqb rd i) false) d (cond (eqb i j) v tv)
put n v tv tn rd d w i j h r l = grind
end : (rd d : ℕ) (w : Bool) (i : ℕ) → ltb rd 32 ≡ true → leb 32 i ≡ true → 0 ≡ cond (cond w (eqb rd i) false) d 0
end rd d true i r l = grind
end rd d false i r l = refl

"""
    o = o.replace("one : (E :", helpers + "one : (E :", 1).replace("pub rf-next :", """zeroth : (E : ℕ → ℕ) (v n : ℕ) (vs ns : List ℕ) (i : ℕ) → eqb i 0 ≡ false → Wrote E vs ns 1 i
    → table E (n ∷ ns) 0 i ≡ cond (cond (writes E) (eqb (dest E) i) false) (value E) (table E (v ∷ vs) 0 i)
unfolding table
zeroth E v n vs ns i nz r = skip (E n % 2 ^ 32) (E v % 2 ^ 32) (table E ns 1 i) (table E vs 1 i) (cond (cond (writes E) (eqb (dest E) i) false) (value E) (table E vs 1 i))
    (cond (writes E) (eqb (dest E) i) false) (value E) i nz (r (grind)) refl

pub rf-next :""").replace("one : (E :", """skip : (n v tn tv r : ℕ) (c : Bool) (d : ℕ) (i : ℕ) → eqb i 0 ≡ false → tn ≡ r → r ≡ cond c d tv → cond (eqb i 0) n tn ≡ cond c d (cond (eqb i 0) v tv)
skip n v tn tv r c d i nz h q = grind

one : (E :""", 1)
    o += "\n-- E: a clock; E': the next one\npub record Later (E E' : ℕ → ℕ) : Type 0 where\n" + "".join(f"  pub l_{nn(n)} : E' v_{nn(n)} % 2 ^ {w[n]} ≡ E n_{nn(n)} % 2 ^ {w[n]}\n" for n in st)
    J = "\n    ; "
    o += """
row : {v v' t t' : ℕ} (i j : ℕ) → v ≡ v' → t ≡ t' → cond (eqb i j) v t ≡ cond (eqb i j) v' t'
row i j p q = grind only (p, q)
pub table-later : (E E' : ℕ → ℕ) → Later E E' → (i : ℕ) → table E' before 0 i ≡ table E after 0 i
unfolding table before after
table-later E E' l i = """ + "".join(f"row i {j} l.l_rf{j} (" for j in range(32)) + "refl" + ")" * 32 + "\n"
    o += f"""
pub later-of : (τ x x' : ℕ → ℕ) → ((k : ℕ) → leb G0 k ≡ true → x' k ≡ x k) → Later (eval net (mix regs τ x)) (eval net (mix regs (step N τ x) x'))
unfolding net chip consts regs state isinput nth nlen isreg rnx V NX
later-of τ x x' s = let L : (w k : ℕ) → state net regs V NX G0 w k ≡ true → _ = λ w k h. later net regs V NX G0 0 0 net-wf τ x x' s w k h in record
    {{ {J.join(f"l_{nn(n)} = later net regs V NX G0 0 0 net-wf τ x x' s {w[n]} k_{nn(n)} refl" for n in st)} }}
""".replace("let L : (w k : ℕ) → state net regs V NX G0 w k ≡ true → _ = λ w k h. later net regs V NX G0 0 0 net-wf τ x x' s w k h in ", "")
    return o


def show(core, V, g, hs):
    """a counterexample: the registers before -> after, the inputs and wires"""
    from cnet import holds
    from btor2 import Circuit
    T, ns, p, ids = small(core.c.nodes, V, g, hs); c = Circuit(); c.nodes = ns; c.n_inputs = core.c.n_inputs
    c.width = [q[0] if op in ("input", "const", "bnot", "band", "bor", "bxor", "ite", "add", "sub") else q[1] + 1 - q[2] if op == "slice" else 1 if op in ("eq", "ult") else 0 for op, *q in ns]
    for i, (op, *q) in enumerate(ns):
        if op == "concat": c.width[i] = c.width[q[1]] + c.width[q[2]]
    e = holds(c, ids, p); xs = [0] * c.n_inputs
    for i, (op, *q) in enumerate(ns):
        if op == "input": xs[q[1]] = e[i]
    f = core.c.eval(xs)
    print("  registers:", "  ".join(f"{n}={f[i]:x}" + (f"->{f[core.N[n]]:x}" if f[core.N[n]] != f[i] else "") for n, i in core.R.items() if (f[i] or f[core.N[n]]) and not n.startswith(("rf", "decode_to", "execute_CsrPlugin_csr", "execute_MulDiv"))))
    print("  wires:", {n: hex(f[i]) for n, i in list(core.O.items()) + list(core.I.items()) if f[i]})


def main():
    ap = argparse.ArgumentParser(); ap.add_argument("btor"); ap.add_argument("out"); ap.add_argument("--only", nargs="*"); ap.add_argument("--search", action="store_true"); ap.add_argument("--glue", action="store_true", help="the modules around the certificates only, sizes from goals.json"); a = ap.parse_args()
    core = Core(a.btor); C, W, G, wi = claims(core); net = core.c.nodes
    kof = lambda n: net[core.R[n]][2]
    V = {"now": {kof(n): core.R[n] for n in core.R}, "then": {kof(n): core.N[n] for n in core.R}, "wire": {i: i for i in range(len(net))}}
    text = {"now": C, "then": C, "wire": W}; cl = lambda c: (c[0], text[c[0]][c[1]])
    os.makedirs(a.out + "/src", exist_ok=True); sizes = {}; bad = 0
    HEAD = f"from Prim.Native.Nat use ℕ, ◌%◌, ◌*◌, ◌/◌, ◌^◌\nfrom std.List use List, [], ◌∷◌, ◌++◌\nfrom sat.Sat.Circuit use Node, {OPS}\n"
    with open(a.out + "/src/Net.antt", "w") as f:
        f.write(f"-- Generated by prove.py from {os.path.basename(a.btor)}. The core's netlist, one clock: registers and inputs are circuit inputs. `consts`\n"
                "-- are inputs no other node uses, the same on every clock: an address of the code memory, its word, and the word's halves decompressed.\n" + HEAD + "from sat.Sat.Seq use Reg\nfrom std.Bool use false, true\n"
                f"\nunfoldable pub chip : List Node\nchip = {lst(net[:core.n_core])}\nunfoldable pub consts : List Node\nconsts = {lst(net[core.n_core:])}\nunfoldable pub net : List Node\nnet = chip ++ consts\n\n-- registers: number, node of the next value\nunfoldable pub regs : List Reg\nregs = [ "
                + ", ".join(f"record {{ k = {kof(n)}; nx = {core.N[n]}; hi = {'true' if n == 'started' else 'false'}; iv = 0 }}" for n in core.regs) + " ]\n"
                f"\n-- the node that reads register k, and the one that holds its next value\nunfoldable pub V : ℕ → ℕ\nV k = {num(V['now'])} / 2 ^ (16 * k) % 2 ^ 16\n"
                f"unfoldable pub NX : ℕ → ℕ\nNX k = {num(V['then'])} / 2 ^ (16 * k) % 2 ^ 16\n\n")
        for n in core.R: f.write(f"abbrev pub k_{n.strip('_')} : ℕ\nk_{n.strip('_')} = {kof(n)}\n")
        for i in range(len(core.ghosts) + 1): f.write(f"abbrev pub G{i} : ℕ\nG{i} = {core.n_core + i}\n")     # the nodes that stand for the constants of the run
        for p, d in (("v", core.R), ("n", core.N), ("i", core.I), ("w", core.O)):
            for n, i in d.items(): f.write(f"abbrev pub {p}_{n.strip('_')} : ℕ\n{p}_{n.strip('_')} = {i}\n")
    with open(a.out + "/src/Clauses.antt", "w") as f:
        f.write("-- Generated by prove.py. c_: about the registers (input k = register k). f_: about one clock (input k = node k of the netlist).\n" + HEAD + "from core.Cut use Cl\nfrom core.Net use NX, V\n\n"
                "abbrev pub now : List Node → Cl\nnow c = record { at = V; ns = c }\nabbrev pub next : List Node → Cl\nnext c = record { at = NX; ns = c }\n"
                "abbrev pub wire : List Node → Cl\nwire c = record { at = λ k. k; ns = c }\n\n")
        for p, d in (("c", C), ("f", W)):
            for n, ns in d.items(): f.write(f"unfoldable pub {p}_{n} : List Node\n{p}_{n} = {lst(ns)}\n")
    term = {"now": lambda n: f"now c_{n}", "then": lambda n: f"next c_{n}", "wire": lambda n: f"wire f_{n}"}
    if a.glue: sizes = json.load(open(a.out + "/goals.json"))
    for n, (g, hs) in ({} if a.glue else G).items():
        if a.only and n not in a.only: continue
        best = None; use = list(hs)
        for _ in range(4):                          # with what it used, once more: fewer clauses, a smaller circuit
            r, inf = refute(net, V, cl(g), [cl(h) for h in use])
            if r is None: break
            fewer = [use[i] for i in r[2]]
            if best is None or inf["hints"] * inf["vars"] < best[1]["hints"] * best[1]["vars"]: best = (r, inf, use)
            if len(fewer) == len(use): break
            use = fewer
        if best is None:
            print(f"{n}: NOT PROVED ({inf[:15]})", flush=True); bad += 1
            if a.only: show(core, V, cl(g), [cl(h) for h in hs])
            continue
        (T, steps, _), inf, use = best; sizes[n] = dict(inf, uses=[h[1] for h in use])
        if a.search: continue
        ul = "[ " + ", ".join(term[k](m) for k, m in use) + " ]" if use else "[]"
        names = sorted({("f_" if k == "wire" else "c_") + m for k, m in [g] + use}); kinds = sorted({"next" if k == "then" else k for k, m in [g] + use})
        with open(f"{a.out}/src/G_{n}.antt", "w") as f:
            f.write(f"""-- Generated by prove.py. {inf['hints']} hints, {inf['vars']} variables.
from Prim.Native.Nat use ℕ, ◌%◌, ◌*◌, ◌/◌, ◌^◌
from std.Bool use true
from std.List use List, [], ◌∷◌
from std.Path use refl, ◌≡◌
from sat.Sat.Circuit use blaster, eval
from sat.Sat.Lrat use checker, unpack_all
from core.Clauses use {', '.join(names + kinds)}
from core.Cut use allv, cut-goal, cutter, val
from core.Net use {'NX, ' if g[0] == 'then' else ''}{'V, ' if any(k == 'now' for k, _ in use) else ''}consts, chip, net

cert : List ℕ
cert = [ {', '.join(str(pack(s)) for s in forget(steps))} ]

pub it : (xs : ℕ → ℕ) → allv (eval net xs) {ul} ≡ true → val (eval net xs) ({term[g[0]](g[1])}) ≡ 1
unfolding net chip consts cert cutter blaster checker{''.join(' ' + x for x in names)}{' NX' if g[0] == 'then' else ''}{' V' if any(k == 'now' for k, _ in use) else ''}
it = cut-goal net (λ a. {num(T)} / 2 ^ (16 * a) % 2 ^ 16) ({term[g[0]](g[1])}) {ul} (unpack_all cert) refl refl refl
""")
    if not a.search and not a.only and not bad: open(a.out + "/src/Steps.antt", "w").write(steps_module(core, C, W, G, sizes, term, kof)); open(a.out + "/src/Regs.antt", "w").write(regs_module(core, term)); open(a.out + "/src/Say.antt", "w").write(say_module(core, W, wi))
    json.dump(sizes, open(a.out + "/goals.json", "w"), indent=1)
    big = sorted(sizes.items(), key=lambda x: -x[1]["hints"])
    for n, s in big[:20]: print(f"{n:28s} {s}"[:230])
    print(f"{len(sizes)} goals, {bad} not proved, {sum(s['hints'] for s in sizes.values())} hints; largest circuit {max([0] + [s['vars'] for s in sizes.values()])} variables")
    return bad


if __name__ == "__main__": sys.exit(1 if main() else 0)
