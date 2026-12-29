#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Synthesize CmdMerge's BTOR2 netlist invariants and one-clock facts, find CaDiCaL LRAT certificates,
and emit AnTT modules (Net, Clauses, G_*, Steps, Regs, Say) checked against proof/cmdmerge/src/Spec.antt."""
import argparse, json, os, re, sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from btor2 import Circuit, Netlist, convert
from cnet import ARGS, Core
import prove as P

A1 = {k: tuple(i + 1 for i in v) for k, v in ARGS.items()}


def clean_name(n):
    return re.sub(r"[\[\]]", "", n).strip("_")


class MergeCore(Core):
    """Core wrapper for CmdMerge's BTOR2 netlist with clean AnTT identifiers."""
    def __init__(self, path):
        super().__init__(path)
        self.regs = {clean_name(k): v for k, v in self.regs.items()}
        self.R = {clean_name(k): v for k, v in self.R.items()}
        self.N = {clean_name(k): v for k, v in self.N.items()}
        self.I = {clean_name(k): v for k, v in self.I.items()}
        self.O = {clean_name(k): v for k, v in self.O.items()}
        self.nwidth = {clean_name(k): v for k, v in self.nwidth.items()}


class Builder:
    """Tiny word-level clause builder for CmdMerge (mirrors proof/spec_nodes.py Obs)."""
    def __init__(self, core, reg_only=False):
        self.core = core
        self.reg_only = reg_only
        self.c = Circuit()
        self.seen = {}
        self.idx = {}

    def _add(self, w, *nd):
        k = (w,) + nd
        if k not in self.seen:
            self.seen[k] = self.c.add(w, *nd)
        return self.seen[k]

    def _src(self, node_id, w):
        if node_id not in self.idx:
            self.idx[node_id] = self._add(w, "input", w, node_id)
        return self.idx[node_id]

    def reg(self, name):
        nid = self.core.R[name]
        w = self.core.nwidth[name]
        key = self.core.c.nodes[nid][2] if self.reg_only else nid
        return self._src(key, w)

    def nxt(self, name):
        assert not self.reg_only
        return self._src(self.core.N[name], self.core.nwidth[name])

    def inp(self, name):
        assert not self.reg_only
        nid = self.core.I[name]
        return self._src(nid, self.core.c.width[nid])

    def out(self, name):
        assert not self.reg_only
        nid = self.core.O[name]
        return self._src(nid, self.core.c.width[nid])

    def k(self, w, v): return self._add(w, "const", w, v & ((1 << w) - 1))
    def eq(self, a, b): return self._add(1, "eq", self.c.width[a], a, b)
    def ult(self, a, b): return self._add(1, "ult", self.c.width[a], a, b)
    def ule(self, a, b): return self.no(self.ult(b, a))
    def add(self, a, b): return self._add(self.c.width[a], "add", self.c.width[a], a, b)
    def sub(self, a, b): return self._add(self.c.width[a], "sub", self.c.width[a], a, b)
    def band(self, a, b): return self._add(self.c.width[a], "band", self.c.width[a], a, b)
    def bnot(self, a): return self._add(self.c.width[a], "bnot", self.c.width[a], a)
    def sl(self, a, hi, lo): return self._add(hi - lo + 1, "slice", a, hi, lo)
    def ite(self, c, a, b): return self._add(self.c.width[a], "ite", self.c.width[a], c, a, b)
    def no(self, a): return self.ite(a, self.k(1, 0), self.k(1, 1))
    def imp(self, a, b): return self.ite(a, b, self.k(1, 1))
    def both(self, a, b): return self.ite(a, b, self.k(1, 0))
    def either(self, a, b): return self.ite(a, self.k(1, 1), b)
    def all(self, *xs):
        r = xs[-1]
        for x in reversed(xs[:-1]):
            r = self.both(x, r)
        return r

    def circuit(self, top):
        seen = set()
        todo = [top]
        while todo:
            i = todo.pop()
            if i not in seen:
                seen.add(i)
                nd = self.c.nodes[i]
                for j in A1[nd[0]]:
                    todo.append(nd[j])
        order = sorted(seen)
        m = {i: j for j, i in enumerate(order)}
        return [
            (self.c.nodes[i][0], *(m[x] if j + 1 in A1[self.c.nodes[i][0]] else x for j, x in enumerate(self.c.nodes[i][1:])))
            for i in order
        ]


def build_claims(core):
    # ---- register invariant: level <= 16 and (r_port__addr + level) % 16 == w_port__addr
    st = Builder(core, reg_only=True)
    lvl = st.reg("level")
    rd = st.reg("r_port__addr")
    wr = st.reg("w_port__addr")
    c_fifo = st.both(st.ule(lvl, st.k(5, 16)), st.eq(st.add(rd, st.sl(lvl, 3, 0)), wr))
    C = {"fifo": st.circuit(c_fifo)}

    # ---- one-clock facts
    b = Builder(core, reg_only=False)
    rst = b.inp("rst")
    hc = b.inp("host_cmd")
    hs = b.inp("host_stb")
    cc = b.inp("cpu_cmd")
    cr = b.inp("cpu_rdy")

    hold = b.reg("hold")
    lvl = b.reg("level")
    rd = b.reg("r_port__addr")
    wr = b.reg("w_port__addr")
    lost = b.reg("host_lost")
    rdy = b.reg("host_ready")

    free = b.eq(hold, b.k(2, 0))
    hasq = b.no(b.eq(lvl, b.k(5, 0)))
    do_read = b.both(free, hasq)
    w_en = b.both(hs, b.either(b.no(free), hasq))
    w_rdy = b.ult(lvl, b.k(5, 16))
    do_write = b.both(w_en, w_rdy)

    w_out = b.out("out")
    w_stb = b.out("out_stb")
    w_cpu = b.out("out_cpu")
    w_take = b.out("cpu_take")

    # masked cpu word (opcode 0x27 = 39 clears bit 2 = mask 4)
    opc_cc = b.sl(cc, 31, 24)
    masked_cc = b.ite(b.eq(opc_cc, b.k(8, 39)), b.band(cc, b.k(32, (~4) & 0xFFFFFFFF)), cc)

    opc_out = b.sl(w_out, 31, 24)
    is_excl = b.either(b.eq(opc_out, b.k(8, 21)), b.eq(opc_out, b.k(8, 35)))

    W = {}
    W["rst_high"] = b.circuit(rst)
    W["rst_low"] = b.circuit(b.no(rst))
    W["start"] = b.circuit(b.all(
        b.eq(b.nxt("level"), b.k(5, 0)),
        b.eq(b.nxt("hold"), b.k(2, 0)),
        b.eq(b.nxt("host_lost"), b.k(16, 0)),
        b.eq(b.nxt("host_ready"), b.k(1, 1)),
        b.eq(b.nxt("r_port__addr"), b.k(4, 0)),
        b.eq(b.nxt("w_port__addr"), b.k(4, 0)),
    ))

    # Combinational and registered outputs
    W["out_stb"] = b.circuit(b.eq(w_stb, b.both(free, b.either(hasq, b.either(hs, cr)))))
    W["out_cpu"] = b.circuit(b.eq(w_cpu, b.all(free, b.no(hasq), b.no(hs), cr)))
    W["cpu_take"] = b.circuit(b.eq(w_take, w_cpu))
    W["out_host"] = b.circuit(b.imp(b.all(free, b.no(hasq), hs), b.eq(w_out, hc)))
    W["out_cpu_w"] = b.circuit(b.imp(b.all(free, b.no(hasq), b.no(hs), cr), b.eq(w_out, masked_cc)))
    W["out_zero"] = b.circuit(b.imp(b.no(w_stb), b.eq(w_out, b.k(32, 0))))
    for j in range(16):
        W[f"out_q{j}"] = b.circuit(b.imp(b.all(free, hasq, b.eq(rd, b.k(4, j))), b.eq(w_out, b.reg(f"storage{j}"))))

    W["w_level"] = b.circuit(b.eq(b.out("level"), lvl))
    W["w_ready"] = b.circuit(b.eq(b.out("host_ready"), rdy))
    W["w_lost"] = b.circuit(b.eq(b.out("host_lost"), lost))

    # Next-state registers (when rst == 0)
    n_lvl_spec = b.ite(b.both(do_write, b.no(do_read)), b.add(lvl, b.k(5, 1)),
                 b.ite(b.both(b.no(do_write), do_read), b.sub(lvl, b.k(5, 1)), lvl))
    W["n_level"] = b.circuit(b.eq(b.nxt("level"), n_lvl_spec))
    W["n_consume"] = b.circuit(b.eq(b.nxt("r_port__addr"), b.ite(do_read, b.add(rd, b.k(4, 1)), rd)))
    W["n_produce"] = b.circuit(b.eq(b.nxt("w_port__addr"), b.ite(do_write, b.add(wr, b.k(4, 1)), wr)))
    n_hold_spec = b.ite(w_stb, b.ite(is_excl, b.k(2, 3), b.k(2, 0)),
                  b.ite(free, b.k(2, 0), b.sub(hold, b.k(2, 1))))
    W["n_hold"] = b.circuit(b.eq(b.nxt("hold"), n_hold_spec))
    W["n_lost"] = b.circuit(b.eq(b.nxt("host_lost"), b.ite(b.both(w_en, b.no(w_rdy)), b.add(lost, b.k(16, 1)), lost)))
    W["n_ready"] = b.circuit(b.eq(b.nxt("host_ready"), b.ule(lvl, b.k(5, 8))))

    for j in range(16):
        st_j = b.reg(f"storage{j}")
        W[f"st{j}"] = b.circuit(b.eq(b.nxt(f"storage{j}"), b.ite(b.both(do_write, b.eq(wr, b.k(4, j))), hc, st_j)))

    G = {
        "r_fifo": (("then", "fifo"), [("wire", "rst_high")]),
        "s_fifo": (("then", "fifo"), [("now", "fifo"), ("wire", "rst_low")]),
        "f_start": (("wire", "start"), [("wire", "rst_high")]),
    }
    for n in W:
        if n not in ("rst_high", "rst_low", "start"):
            G["f_" + n] = (("wire", n), [("now", "fifo"), ("wire", "rst_low")])
    return C, W, G


def emit_net(core, out_src, btor_name):
    net = core.c.nodes
    kof = lambda n: net[core.R[n]][2]
    V_now = {kof(n): core.R[n] for n in core.R}
    V_then = {kof(n): core.N[n] for n in core.R}
    HEAD = f"from Prim.Native.Nat use ℕ, ◌%◌, ◌*◌, ◌/◌, ◌^◌\nfrom std.List use List, [], ◌∷◌, ◌++◌\nfrom sat.Sat.Circuit use Node, {P.OPS}\n"
    with open(out_src / "Net.antt", "w") as f:
        f.write(
            f"-- Generated from {btor_name}. CmdMerge netlist (one clock).\n" + HEAD
            + "from sat.Sat.Seq use Reg\nfrom std.Bool use false, true\n\n"
            + f"unfoldable pub net : List Node\nnet = {P.lst(net)}\n\n"
            + "unfoldable pub regs : List Reg\nregs = [ "
            + ", ".join(f"record {{ k = {kof(n)}; nx = {core.N[n]}; hi = false; iv = 0 }}" for n in core.regs)
            + " ]\n\n"
            + f"unfoldable pub V : ℕ → ℕ\nV k = {P.num(V_now)} / 2 ^ (16 * k) % 2 ^ 16\n"
            + f"unfoldable pub NX : ℕ → ℕ\nNX k = {P.num(V_then)} / 2 ^ (16 * k) % 2 ^ 16\n\n"
            + f"abbrev pub G0 : ℕ\nG0 = {core.c.n_inputs}\n\n"
        )
        for n in core.R:
            f.write(f"abbrev pub k_{n} : ℕ\nk_{n} = {kof(n)}\n")
        for p, d in (("v", core.R), ("n", core.N), ("i", core.I), ("w", core.O)):
            for n, i in d.items():
                f.write(f"abbrev pub {p}_{n} : ℕ\n{p}_{n} = {i}\n")


def emit_clauses(C, W, out_src):
    HEAD = f"from Prim.Native.Nat use ℕ, ◌%◌, ◌*◌, ◌/◌, ◌^◌\nfrom std.List use List, [], ◌∷◌, ◌++◌\nfrom sat.Sat.Circuit use Node, {P.OPS}\n"
    with open(out_src / "Clauses.antt", "w") as f:
        f.write(
            "-- Generated by prove.py.\n" + HEAD
            + "from core.Cut use Cl\nfrom core.Net use NX, V\n\n"
            + "abbrev pub now : List Node → Cl\nnow c = record { at = V; ns = c }\n"
            + "abbrev pub next : List Node → Cl\nnext c = record { at = NX; ns = c }\n"
            + "abbrev pub wire : List Node → Cl\nwire c = record { at = λ k. k; ns = c }\n\n"
        )
        for p, d in (("c", C), ("f", W)):
            for n, ns in d.items():
                f.write(f"unfoldable pub {p}_{n} : List Node\n{p}_{n} = {P.lst(ns)}\n")


def emit_steps(core, C, W, G, sizes, term, out_src):
    fac = [n for n in W if n not in ("rst_high", "rst_low", "start")]
    kind = {n: "now" for n in C} | {n: "wire" for n in W}
    src = lambda n: "i" if n == "fifo" else "r"

    def uses(goal, get=src):
        us = sizes[goal]["uses"]
        r = "allv-nil E"
        for j in range(len(us) - 1, -1, -1):
            rest = ", ".join(term[kind[m]](m) for m in us[j + 1:])
            r = f"allv-cons E ({term[kind[us[j]]](us[j])}) {'[ ' + rest + ' ]' if rest else '[]'} {get(us[j])} ({r})"
        return r

    J = "\n  ; "
    o = f"""-- Generated by prove.py. Invariant induction and one-clock facts for CmdMerge.
from Prim.Native.Nat use suc, zero, ℕ
from native.Bool use leb
from std.Bool use true
from std.List use List, [], ◌∷◌
from std.Path use refl, ◌≡◌, ◌∙◌
from sat.Sat.Circuit use eval
from sat.Sat.Seq use Sys, mix, next as step, run
from core.Clauses use {', '.join(['c_fifo'] + ['f_' + n for n in W] + ['next', 'now', 'wire'])}
from core.Cut use allv-cons, allv-nil, val
from core.Net use G0, NX, V, net, regs
from core.Shift use inputs, isinput, put, put-eval, put-run, regsin, shift-val, state, under
from core.Sim use below, nth, sys, wf
""" + "".join(f"use core.G_{n}\n" for n in G)
    o += """
abbrev pub N : Sys
N = sys net regs 0 0

pub net-wf : wf 0 net ≡ true
unfolding net wf below
net-wf = refl

pub closed : inputs (under G0) net ≡ true
unfolding net inputs
closed = refl

pub regs-in : regsin (sat.Sat.Seq.nlen net) regs ≡ true
unfolding regs net sat.Sat.Seq.nlen regsin
regs-in = refl

abbrev pub Inv : (ℕ → ℕ) → Type 0
Inv E = val E (now c_fifo) ≡ 1

pub record Facts (E : ℕ → ℕ) : Type 0 where
""" + "".join(f"  pub o_{n} : val E (wire f_{n}) ≡ 1\n" for n in fac)
    o += f"""
pub start : (xs : ℕ → ℕ) → val (eval net xs) (wire f_rst_high) ≡ 1 → val (eval net xs) (wire f_start) ≡ 1
start xs r = let E : ℕ → ℕ = eval net xs in G_f_start.it xs ({uses('f_start', lambda m: 'r')})

first : (xs : ℕ → ℕ) → val (eval net xs) (wire f_rst_high) ≡ 1 → val (eval net xs) (next c_fifo) ≡ 1
first xs r = let E : ℕ → ℕ = eval net xs in G_r_fifo.it xs ({uses('r_fifo', lambda m: 'r')})

kept : (xs : ℕ → ℕ) → Inv (eval net xs) → val (eval net xs) (wire f_rst_low) ≡ 1 → val (eval net xs) (next c_fifo) ≡ 1
kept xs i r = let E : ℕ → ℕ = eval net xs in G_s_fifo.it xs ({uses('s_fifo')})

pub facts : (xs : ℕ → ℕ) → Inv (eval net xs) → val (eval net xs) (wire f_rst_low) ≡ 1 → Facts (eval net xs)
facts xs i r = let E : ℕ → ℕ = eval net xs in record
  {{ {J.join(f"o_{n} = G_f_{n}.it xs ({uses('f_' + n)})" for n in fac)} }}

unfoldable pub clean-x : (ℕ → ℕ) → ℕ → ℕ
clean-x x = put G0 (λ _. 0) x

pub steady : (x x' : ℕ → ℕ) (k : ℕ) → leb G0 k ≡ true → clean-x x' k ≡ clean-x x k
unfolding clean-x put
steady x x' k h = grind

pub shift : (τ x x' : ℕ → ℕ) → val (eval net (mix regs τ (clean-x x))) (next c_fifo) ≡ 1 → Inv (eval net (mix regs (step N τ (clean-x x)) (clean-x x')))
unfolding net regs inputs state isinput nth sat.Sat.Seq.nlen sat.Sat.Seq.isreg sat.Sat.Seq.rnx V NX c_fifo
shift τ x x' a = shift-val net regs V NX G0 0 0 net-wf c_fifo refl τ (clean-x x) (clean-x x') (steady x x') ∙ a

abbrev pub At : (ℕ → ℕ) → (ℕ → ℕ → ℕ) → ℕ → ℕ → ℕ
At σ xs n = eval net (mix regs (run N σ (λ i. clean-x (xs i)) n) (clean-x (xs n)))

pub inv : (σ : ℕ → ℕ) (xs : ℕ → ℕ → ℕ) → val (At σ xs 0) (wire f_rst_high) ≡ 1
    → ((n : ℕ) → val (At σ xs (suc n)) (wire f_rst_low) ≡ 1) → (n : ℕ) → Inv (At σ xs (suc n))
unfolding run
inv σ xs r l zero = shift σ (xs 0) (xs 1) (first (mix regs σ (clean-x (xs 0))) r)
inv σ xs r l (suc n) =
  let τ : ℕ → ℕ = run N σ (λ i. clean-x (xs i)) (suc n) in
  shift τ (xs (suc n)) (xs (suc (suc n))) (kept (mix regs τ (clean-x (xs (suc n)))) (inv σ xs r l n) (l n))
"""
    return o


def emit_regs(core, out_src):
    st = sorted(core.R)
    w = core.nwidth
    J = "\n  ; "
    v_imports = ", ".join(["v_" + n for n in st] + ["n_" + n for n in st] + ["k_" + n for n in st] + ["i_host_cmd", "i_host_stb", "w_out", "G0", "NX", "V", "net", "regs"])
    f_imports = ", ".join([f"f_st{j}" for j in range(16)] + [f"f_out_q{j}" for j in range(16)] + ["wire"])
    vs = lambda i: "[ " + ", ".join(f"v_storage{j}" for j in range(i, 16)) + " ]" if i < 16 else "[]"
    ns = lambda i: "[ " + ", ".join(f"n_storage{j}" for j in range(i, 16)) + " ]" if i < 16 else "[]"
    o = f"""-- Generated by prove.py. Circular buffer storage[0..15] as a table, next-clock register transfer.
from Prim.Native.Nat use suc, zero, ℕ, ◌%◌, ◌+◌, ◌/◌, ◌^◌
from native.Bool use eqb, leb, ltb
from std.Bool use Bool, cond, false, not, true, ◌&&◌, ◌||◌
from std.List use List, [], ◌∷◌
from std.Path use ap, refl, sym, ◌≡◌, ◌∙◌
from sat.Sat.Circuit use eval
from sat.Sat.Seq use isreg, mix, nlen, next as step, rnx
from core.Clauses use {f_imports}
from core.Cond use absurd
from core.Mean use reader, said-of
from core.Net use {v_imports}
from core.Shift use isinput, later, state
from core.Sim use nth
from core.Steps use Facts, N, clean-x, net-wf, steady

abbrev pub on : (ℕ → ℕ) → ℕ → Bool
on E v = eqb (E v % 2) 1

unfoldable pub table : (ℕ → ℕ) → List ℕ → ℕ → ℕ → ℕ
table E [] j i = 0
table E (v ∷ vs) j i = cond (eqb i j) (E v % 2 ^ 32) (table E vs (suc j) i)

unfoldable pub before : List ℕ
before = [ {', '.join(f'v_storage{j}' for j in range(16))} ]
unfoldable pub after : List ℕ
after = [ {', '.join(f'n_storage{j}' for j in range(16))} ]

abbrev pub do-write-e : (ℕ → ℕ) → Bool
do-write-e E =
  let free : Bool = eqb (E v_hold % 4) 0 in
  let hasq : Bool = not (eqb (E v_level % 32) 0) in
  on E i_host_stb && (not free || hasq) && ltb (E v_level % 32) 16

abbrev pub wr-idx : (ℕ → ℕ) → ℕ
wr-idx E = E v_w_port__addr % 16

abbrev pub rd-idx : (ℕ → ℕ) → ℕ
rd-idx E = E v_r_port__addr % 16

abbrev pub hc-val : (ℕ → ℕ) → ℕ
hc-val E = E i_host_cmd % 2 ^ 32

-- Storage update across all 16 slots
put-slot : (n v tv tn wr d : ℕ) (w : Bool) (i j : ℕ)
    → eqb n (cond (cond w (eqb wr j) false) d v) ≡ true
    → (leb (suc j) i ≡ true → tn ≡ cond (cond w (eqb wr i) false) d tv) → leb j i ≡ true
    → cond (eqb i j) n tn ≡ cond (cond w (eqb wr i) false) d (cond (eqb i j) v tv)
put-slot n v tv tn wr d w i j h r l = grind

end-slot : (wr d : ℕ) (w : Bool) (i : ℕ) → ltb wr 16 ≡ true → leb 16 i ≡ true → 0 ≡ cond (cond w (eqb wr i) false) d 0
end-slot wr d true i r l = grind
end-slot wr d false i r l = refl

abbrev Wrote : (ℕ → ℕ) → List ℕ → List ℕ → ℕ → ℕ → Type 0
Wrote E vs ns j i = leb j i ≡ true → table E ns j i ≡ cond (cond (do-write-e E) (eqb (wr-idx E) i) false) (hc-val E) (table E vs j i)

one-st : (E : ℕ → ℕ) (v n : ℕ) (vs ns : List ℕ) (j i : ℕ)
    → eqb (E n % 2 ^ 32) (cond (cond (do-write-e E) (eqb (wr-idx E) j) false) (hc-val E) (E v % 2 ^ 32)) ≡ true
    → Wrote E vs ns (suc j) i → Wrote E (v ∷ vs) (n ∷ ns) j i
unfolding table
one-st E v n vs ns j i h r = put-slot (E n % 2 ^ 32) (E v % 2 ^ 32) (table E vs (suc j) i) (table E ns (suc j) i) (wr-idx E) (hc-val E) (do-write-e E) i j h r

none-st : (E : ℕ → ℕ) (i : ℕ) → Wrote E [] [] 16 i
unfolding table
none-st E i h = end-slot (wr-idx E) (hc-val E) (do-write-e E) i (grind) h

norm-dw : (E : ℕ → ℕ) (j : ℕ)
    → cond (cond (on E i_host_stb) (cond (cond (eqb (E v_hold % 4) 0) false true) true (cond (eqb (E v_level % 32) 0) false true)) false) (ltb (E v_level % 32) 16) false ≡ do-write-e E
norm-dw E j = grind

pub st-next : (E : ℕ → ℕ) → Facts E → (i : ℕ) → table E after 0 i ≡ cond (cond (do-write-e E) (eqb (wr-idx E) i) false) (hc-val E) (table E before 0 i)
unfolding reader before after {' '.join(f'f_st{j}' for j in range(16))}
st-next E f i = (
"""
    for j in range(16):
        o += f"  one-st E v_storage{j} n_storage{j} {vs(j + 1)} {ns(j + 1)} {j} i (grind (said-of E (wire f_st{j}) f.o_st{j})) (\n"
    o += "  none-st E i" + ")" * 16 + ") (grind)\n"

    # Reading head element from storage[r_port__addr] when free && hasq
    o += f"""
-- Head of queue output: when free and level != 0, w_out == storage[r_port__addr]
out-q-go : (E : ℕ → ℕ) (v : ℕ) (vs : List ℕ) (j : ℕ)
    → (eqb (rd-idx E) j ≡ true → E w_out % 2 ^ 32 ≡ E v % 2 ^ 32)
    → (leb (suc j) (rd-idx E) ≡ true → E w_out % 2 ^ 32 ≡ table E vs (suc j) (rd-idx E))
    → leb j (rd-idx E) ≡ true → E w_out % 2 ^ 32 ≡ table E (v ∷ vs) j (rd-idx E)
unfolding table
out-q-go E v vs j h r l = by (eqb (rd-idx E) j) refl
  where
    by : (c : Bool) → eqb (rd-idx E) j ≡ c → E w_out % 2 ^ 32 ≡ cond (eqb (rd-idx E) j) (E v % 2 ^ 32) (table E vs (suc j) (rd-idx E))
    by true e = h e ∙ sym (grind only (e))
    by false e = r (grind only (l, e)) ∙ sym (grind only (e))

out-q-end : (E : ℕ → ℕ) → leb 16 (rd-idx E) ≡ true → E w_out % 2 ^ 32 ≡ table E [] 16 (rd-idx E)
out-q-end E l = absurd (grind only (l))

pub out-q-head : (E : ℕ → ℕ) → Facts E → eqb (E v_hold % 4) 0 ≡ true → eqb (E v_level % 32) 0 ≡ false
    → E w_out % 2 ^ 32 ≡ table E before 0 (rd-idx E)
unfolding reader before {' '.join(f'f_out_q{j}' for j in range(16))}
out-q-head E f hf hl = (
"""
    for j in range(16):
        o += f"  out-q-go E v_storage{j} {vs(j + 1)} {j} (λ e. grind (said-of E (wire f_out_q{j}) f.o_out_q{j}, hf, hl, e)) (\n"
    o += "  out-q-end E" + ")" * 16 + ") (grind)\n"

    o += "\npub record Later (E E' : ℕ → ℕ) : Type 0 where\n"
    for n in st:
        o += f"  pub l_{n} : E' v_{n} % 2 ^ {w[n]} ≡ E n_{n} % 2 ^ {w[n]}\n"
    o += """
row : {v v' t t' : ℕ} (i j : ℕ) → v ≡ v' → t ≡ t' → cond (eqb i j) v t ≡ cond (eqb i j) v' t'
row i j p q = grind only (p, q)

pub table-later : (E E' : ℕ → ℕ) → Later E E' → (i : ℕ) → table E' before 0 i ≡ table E after 0 i
unfolding table before after
table-later E E' l i = """ + "".join(f"row i {j} l.l_storage{j} (" for j in range(16)) + "refl" + ")" * 16 + "\n"

    o += f"""
pub later-of : (τ x x' : ℕ → ℕ) → Later (eval net (mix regs τ (clean-x x))) (eval net (mix regs (step N τ (clean-x x)) (clean-x x')))
unfolding net regs state isinput nth nlen isreg rnx V NX
later-of τ x x' = record
  {{ {J.join(f"l_{n} = later net regs V NX G0 0 0 net-wf τ (clean-x x) (clean-x x') (steady x x') {w[n]} k_{n} refl" for n in st)} }}
"""
    return o


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("btor")
    ap.add_argument("out")
    ap.add_argument("--search", action="store_true")
    a = ap.parse_args()

    core = MergeCore(a.btor)
    C, W, G = build_claims(core)
    net = core.c.nodes
    kof = lambda n: net[core.R[n]][2]
    V = {
        "now": {kof(n): core.R[n] for n in core.R},
        "then": {kof(n): core.N[n] for n in core.R},
        "wire": {i: i for i in range(len(net))},
    }
    text = {"now": C, "then": C, "wire": W}
    cl = lambda c: (c[0], text[c[0]][c[1]])
    term = {"now": lambda n: f"now c_{n}", "then": lambda n: f"next c_{n}", "wire": lambda n: f"wire f_{n}"}

    out_src = Path(a.out) / "src"
    out_src.mkdir(parents=True, exist_ok=True)
    sizes = {}
    bad = 0

    for n, (g, hs) in G.items():
        best = None
        use = list(hs)
        for _ in range(4):
            r, inf = P.refute(net, V, cl(g), [cl(h) for h in use])
            if r is None:
                break
            fewer = [use[i] for i in r[2]]
            if best is None or inf["hints"] * inf["vars"] < best[1]["hints"] * best[1]["vars"]:
                best = (r, inf, list(use))
            if len(fewer) == len(use):
                break
            use = fewer
        if best is None:
            print(f"{n}: NOT PROVED ({inf})", flush=True)
            bad += 1
            continue
        (T, steps, _), inf, use = best
        sizes[n] = dict(inf, uses=[h[1] for h in use])
        if a.search:
            continue
        ul = "[ " + ", ".join(term[k](m) for k, m in use) + " ]" if use else "[]"
        names = sorted({("f_" if k == "wire" else "c_") + m for k, m in [g] + use})
        kinds = sorted({"next" if k == "then" else k for k, m in [g] + use})
        with open(out_src / f"G_{n}.antt", "w") as f:
            f.write(
                f"-- Generated by prove.py. {inf['hints']} hints, {inf['vars']} variables.\n"
                "from Prim.Native.Nat use ℕ, ◌%◌, ◌*◌, ◌/◌, ◌^◌\n"
                "from std.Bool use true\n"
                "from std.List use List, [], ◌∷◌\n"
                "from std.Path use refl, ◌≡◌\n"
                "from sat.Sat.Circuit use blaster, eval\n"
                "from sat.Sat.Lrat use checker, unpack_all\n"
                f"from core.Clauses use {', '.join(names + kinds)}\n"
                "from core.Cut use allv, cut-goal, cutter, val\n"
                f"from core.Net use {'NX, ' if g[0] == 'then' else ''}{'V, ' if any(k == 'now' for k, _ in use) else ''}net\n\n"
                f"cert : List ℕ\ncert = [ {', '.join(str(P.pack(s)) for s in P.forget(steps))} ]\n\n"
                f"pub it : (xs : ℕ → ℕ) → allv (eval net xs) {ul} ≡ true → val (eval net xs) ({term[g[0]](g[1])}) ≡ 1\n"
                f"unfolding net cert cutter blaster checker{''.join(' ' + x for x in names)}"
                f"{' NX' if g[0] == 'then' else ''}{' V' if any(k == 'now' for k, _ in use) else ''}\n"
                f"it = cut-goal net (λ a. {P.num(T)} / 2 ^ (16 * a) % 2 ^ 16) ({term[g[0]](g[1])}) {ul} (unpack_all cert) refl refl refl\n"
            )

    if not a.search and not bad:
        emit_net(core, out_src, os.path.basename(a.btor))
        emit_clauses(C, W, out_src)
        with open(out_src / "Steps.antt", "w") as f:
            f.write(emit_steps(core, C, W, G, sizes, term, out_src))
        with open(out_src / "Regs.antt", "w") as f:
            f.write(emit_regs(core, out_src))

    print(
        f"{len(sizes)} goals, {bad} not proved, "
        f"{sum(s['hints'] for s in sizes.values())} hints; "
        f"largest circuit {max([0] + [s['vars'] for s in sizes.values()])} variables; "
        f"total solve {sum(s['solve_s'] for s in sizes.values()):.2f}s"
    )
    return bad


if __name__ == "__main__":
    sys.exit(1 if main() else 0)
