# SPDX-License-Identifier: MIT
"""Generate RV32.step proofs for unsigned loops with a loaded stride."""
import argparse
import hashlib
import json
from pathlib import Path

from bounds import analyse, alternatives


def loops(code):
    for i in code.values():
        if i.op not in ("bltu", "bgeu"):
            continue
        x, bound, dest = i.args
        load = code.get(int(dest, 16))
        if not load or load.op not in ("lbu", "lhu", "lw"):
            continue
        delta = load.args[0]
        if "x0" in (x, bound, delta) or len({x, bound, delta}) != 3:
            continue
        up = i.op == "bltu"
        update = code.get(load.pc+len(load.raw))
        if not update or update.op != ("add" if up else "sub"):
            continue
        if update.args not in ([x, x, delta], [x, delta]):
            continue
        jump = code.get(update.pc+len(update.raw))
        if not jump or jump.op not in ("j", "jal") or alternatives(jump) != ((i.pc,),):
            continue
        yield dict(header=i.pc, exit=i.pc+len(i.raw), load=load.pc, update=update.pc,
                   jump=jump.pc, up=up, cursor=int(x[1:]), bound=int(bound[1:]),
                   delta=int(delta[1:]), symbol=i.symbol)


def emit(code, row):
    pcs = [row[k] for k in ("header", "load", "update", "jump")]
    words = "0"
    for pc in reversed(pcs):
        raw = code[pc].raw
        for n in range(0, len(raw), 2):
            half = int.from_bytes(raw[n:n+2], "little")
            words = f"cond (eqb i {(pc+n)//2}) {half} ({words})"
    x, b, d = row["cursor"], row["bound"], row["delta"]
    up = row["up"]
    guard = f"ltb ((s j).x {x}) limit"
    if not up:
        guard = f"not ({guard})"
    cap = f"limit ≤ (s j).x {x} + ticks n lo" if up else f"(s j).x {x} < limit + ticks n lo"
    nowrap = "limit + hi ≤ W" if up else "hi ≤ limit"
    stride = f"loaded (f3 (fetch code {pcs[1]}).0) (eaddr (s k) (fetch code {pcs[1]}).0) (ld k)"
    src = f"""-- Generated from linked instruction halfwords
from Prim.Native.Nat use ℕ, zero, suc, ◌+◌, ◌≤◌, ◌<◌
from std.List use List, [], ◌∷◌
from std.Bool use true, cond{"" if up else ", not"}
from std.Path use refl, ◌≡◌
from native.Bool use ltb, eqb
from core.Rv32 use Cpu, W, fetch, step, loaded, f3, eaddr
from core.Stride use Run, Visit, Left, leave
from core.Batch use ticks
use core.Rv32
use core.Base

unfoldable pub code : ℕ → ℕ
code i = {words}
unfoldable pub pcs : List ℕ
pcs = {' ∷ '.join(map(str, pcs))} ∷ []

pub record Head (s : ℕ → Cpu) (limit lo n j : ℕ) : Type 0 where
  pub pc : (s j).pc ≡ {pcs[0]}
  pub bound : (s j).x {b} ≡ limit
  pub word : (s j).x {x} < W
  pub cap : {cap}

abbrev pub Exit : (ℕ → Cpu) → ℕ → Type 0
Exit s j = (s j).pc ≡ {row['exit']}

pub record Env (s : ℕ → Cpu) (ld : ℕ → ℕ) (limit lo hi : ℕ) : Type 0 where
  pub flow : Run code pcs s ld
  pub positive : 0 < lo
  pub safe : {nowrap}
  pub range : (k : ℕ) → (s k).pc ≡ {pcs[1]} → (lo ≤ {stride}) × ({stride} ≤ hi)

visit : (s : ℕ → Cpu) (ld : ℕ → ℕ) (limit lo hi : ℕ) → Env s ld limit lo hi
    → (n j : ℕ) → Head s limit lo n j → Visit (Head s limit lo) (Exit s) n j
unfolding pcs code step fetch Rv32.expand Rv32.r_type Rv32.i_type Rv32.sw_type Rv32.j_type Rv32.b_type
  Rv32.legal Rv32.exec Rv32.unspecified Rv32.counter Rv32.is_alu Rv32.is_base Rv32.reads_0 Rv32.alu
  Rv32.shift Rv32.muldiv Rv32.taken Rv32.imm_s Rv32.imm_b Rv32.imm_j Rv32.imm_u Rv32.set Base.elem ticks
visit s ld limit lo hi env n j h =
  let a = env.flow.advance j (grind only (h.pc)) in
  let u = env.flow.aligned j (grind only (h.pc)) in
  record {{ more = {guard}
         ; exit = λ e. grind only (a, u, h.pc, h.bound, e)
         ; positive = λ e. positive e n refl
         ; repeat = λ e m size. again e m size }}
  where
    positive : {guard} ≡ true → (k : ℕ) → n ≡ k → 0 < n
    positive e zero eq = grind only (e, eq, h.cap)
    positive e (suc m) eq = grind only (eq)
    again : {guard} ≡ true → (m : ℕ) → n ≡ suc m
        → Head s limit lo m (suc (suc (suc (suc j))))
    again e m size =
"""
    j = "j"
    facts = ["h.pc", "h.bound", "e"]
    for ix in range(4):
        pc = "h.pc" if ix == 0 else f"p{ix}"
        for var, field in [("a", "advance"), ("u", "aligned")]:
            src += f"      let {var}{ix} = env.flow.{field} {j} (grind only ({pc})) in\n"
            facts.append(f"{var}{ix}")
        j = f"(suc {j})"
        if ix < 3:
            src += f"      let p{ix+1} : (s {j}).pc ≡ {pcs[ix+1]} = grind only ({', '.join(facts)}) in\n"
            facts.append(f"p{ix+1}")
    facts = ", ".join(facts)
    src += f"""      let r = env.range (suc j) p1 in
      let z = (s (suc (suc j))).x {d} in
      let low : lo ≤ z = grind only (r.0, a1, u1, p1) in
      let high : z ≤ hi = grind only (r.1, a1, u1, p1) in
      record {{ pc = grind only ({facts})
             ; bound = grind only ({facts})
             ; word = grind only ({facts}, h.word, low, high, env.safe)
             ; cap = grind only ({facts}, h.cap, size, h.word, low, high, env.safe) }}

pub exits : (s : ℕ → Cpu) (ld : ℕ → ℕ) (limit lo hi : ℕ) → Env s ld limit lo hi
    → (n j : ℕ) → Head s limit lo n j → Left (Exit s) n j
exits s ld limit lo hi env = leave (Head s limit lo) (Exit s) (visit s ld limit lo hi env)
"""
    return src


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("binary", type=Path)
    p.add_argument("out", type=Path)
    args = p.parse_args()
    image, code, _, _ = analyse(args.binary)
    rows = list(loops(code))
    if not rows:
        raise SystemExit("no stride loops")
    for row in rows:
        name = f"Loop{row['header']:x}"
        (args.out/"proj/src"/f"{name}.antt").write_text(emit(code, row))
        print(name)
    (args.out/"loops.json").write_text(json.dumps(dict(sha256=hashlib.sha256(image).hexdigest(),
                                                       loops=rows), indent=2)+"\n")
