# SPDX-License-Identifier: MIT
"""Instantiate a bounded receive batch using linked instruction halfwords."""
import hashlib
import json
from pathlib import Path
import os
import subprocess
import sys

from generate import disassemble, literal, steps, HEADER, UNFOLD
from verify_bytes import verify
from chain import chain, dispatcher, observations
from links import enqueue, dequeue
from routes import restore, notify, requeue


def extract(insns, symbol):
    block = [i for i in insns if i.symbol == symbol]
    prefix, test, copy = block[:7], block[7:10], block[16:20]
    if ([i.op for i in test] != ["lw", "andi", "bnez"] or
            [i.op for i in copy] != ["add", "sb", "addi", "bne"]):
        raise ValueError("unexpected receive loop")
    for a, b in zip(block, block[1:20]):
        if a.pc + len(a.raw) != b.pc:
            raise ValueError("gap in linked code")
    return prefix, test, copy, block[:20]


def emit(blocks, address, mask, capacity):
    prefix, test, copy, block = blocks
    lo = prefix[0].pc
    hi = copy[-1].pc + len(copy[-1].raw)
    empty = test[-1].pc + len(test[-1].raw)
    start = test[0].pc
    lines = [HEADER, 'from core.Batch use Round, Result, run, ticks', f"""
unfoldable pub code : ℕ → ℕ
code i = {literal(block)}

abbrev pub lo : ℕ
lo = {lo}
abbrev pub hi : ℕ
hi = {hi}
abbrev count : (ℕ → Cpu) → ℕ → ℕ
count s j = (s j).x 11
abbrev vacant : ℕ → Bool
vacant v = eqb (bit_and v {mask}) 0

abbrev pub Valid : (ℕ → Cpu) → (ℕ → ℕ) → ℕ → Type 0
Valid s ld j = (access code (s j) ≡ load {address} 4) × (vacant (ld j) ≡ false)

abbrev pub Copied : (ℕ → Cpu) → (ℕ → ℕ) → ℕ → ℕ → Type 0
Copied s ld j k = access code (s (suc (suc (suc (suc j))))) ≡
    store (((s 7).x 2 + k) % W) 1 (ld j % 256)

abbrev pub History : (ℕ → Cpu) → (ℕ → ℕ) → ℕ → Type 0
History s ld n = (k : ℕ) → k < n → (Valid s ld (7 + 7 * k)) × (Copied s ld (7 + 7 * k) k)

extend : (s : ℕ → Cpu) (ld : ℕ → ℕ) (n j m : ℕ) → History s ld n
    → j ≡ 7 + 7 * n → Valid s ld j → Copied s ld j n → m ≡ suc n → History s ld m
extend s ld n j m history pos good copied inc k small = choose (ltb k n) refl
  where
    choose : (b : Bool) → ltb k n ≡ b → (Valid s ld (7 + 7 * k)) × (Copied s ld (7 + 7 * k) k)
    choose true e = history k (grind only (e))
    choose false e = ((grind only (good.0, e, inc, small, pos), grind only (good.1, e, inc, small, pos)),
                      grind only (copied, e, inc, small, pos))

pub record Head (s : ℕ → Cpu) (ld : ℕ → ℕ) (j : ℕ) : Type 0 where
  pub live : active s lo hi j ≡ true
  pub pc : (s j).pc ≡ {start}
  pub buffer : (s j).x 12 ≡ (s 7).x 2
  pub ptr : (s j).x 15 ≡ {address}
  pub cap : (s j).x 10 ≡ {capacity}
  pub pos : j ≡ 7 + 7 * count s j
  pub history : History s ld (count s j)
  pub small : count s j < {capacity}
  pub zero : (s j).x 0 ≡ 0

pub record Out (s : ℕ → Cpu) (ld : ℕ → ℕ) (j : ℕ) : Type 0 where
  pub live : active s lo hi j ≡ true
  pub pc : (s j).pc ≡ cond (eqb (count s j) {capacity}) hi {empty}
  pub history : History s ld (count s j)
  pub end_index : j ≡ 7 + 7 * count s j + cond (eqb (count s j) {capacity}) 0 3
  pub empty : count s j < {capacity} → (access code (s (7 + 7 * count s j)) ≡ load {address} 4)
      × (vacant (ld (7 + 7 * count s j)) ≡ true)
  pub size : count s j ≤ {capacity}

pub enter : (s : ℕ → Cpu) (ld t : ℕ → ℕ) (gap : ℕ) → Flow code s ld t lo hi gap
    → (s 0).pc ≡ lo → (s 0).x 0 ≡ 0 → (s 0).x 2 % 4 ≡ 0
    → (Head s ld 7) × ((count s 7 ≡ 0) × (t 7 ≤ t 0 + 7 * gap))
{UNFOLD}enter s ld t gap f pc x aligned =
  let init : active s lo hi 0 ≡ true = refl in"""]
    _, why, pace = steps(lines, prefix, "0", ["pc", "x", "aligned"], "init",
                         {3: {0: 0, 2: "((s 0).x 2 + 4294967216) % W", 15: address - 512}})
    lines.append(f"""  let initial : count s 7 ≡ 0 = grind only ({why}) in
  (record {{ pos = grind only (initial); history = λ k lt. grind only (lt, initial)
          ; live = live6; buffer = grind only ({why}); pc = grind only ({why}); ptr = grind only ({why})
          ; cap = grind only ({why}); small = grind only ({why}); zero = grind only ({why}) }},
          (grind only ({why}), grind only ({pace})))

abbrev Step : (ℕ → Cpu) → (ℕ → ℕ) → (ℕ → ℕ) → ℕ → ℕ → Type 0
Step s ld t gap j = Round (Head s ld) (Out s ld) (count s) t (7 * gap) j

pub read : (s : ℕ → Cpu) (ld : ℕ → ℕ) (j : ℕ) → Head s ld j → access code (s j) ≡ load {address} 4
{UNFOLD}read s ld j h = grind only (h.pc, h.ptr)

visit : (s : ℕ → Cpu) (ld t : ℕ → ℕ) (gap : ℕ) → Flow code s ld t lo hi gap
    → (j : ℕ) → Head s ld j → (b : Bool) → vacant (ld j) ≡ b → Step s ld t gap j
{UNFOLD}visit s ld t gap f j h true e =""")
    facts = ["h.pc", "h.ptr", "h.cap", "h.small", "h.zero", "e"]
    j, why, pace = steps(lines, test, "j", facts.copy(), "h.live")
    lines.append(f"""  let same : count s {j} ≡ count s j = grind only ({why}) in
  record {{ next = {j}; by = grind only ({pace}); more = false
         ; later = λ bad. grind only (bad); again = λ bad. grind only (bad)
         ; done = λ done. record {{ live = live2
             ; history = λ k lt. h.history k (grind only (lt, same))
             ; end_index = grind only (same, h.pos, h.small)
             ; empty = λ lt. (grind only (same, h.pos, read s ld j h), grind only (same, e, h.pos))
             ; pc = grind only ({why}); size = grind only ({why}) }} }}
visit s ld t gap f j h false e =""")
    j, why, pace = steps(lines, test + copy, "j", facts + ["h.buffer"], "h.live",
                         {3: {0: 0, 15: address, 10: capacity, 11: "count s j", 12: "(s 7).x 2", 14: "ld j"}})
    why += ", h.small"
    lines.append(f"""  let inc : count s {j} ≡ suc (count s j) = grind only ({why}) in
  let copied : Copied s ld j (count s j) = grind only (at3x11, at3x12, at3x14, p3, d3, p4) in
  let history = extend s ld (count s j) j (count s {j}) h.history h.pos (read s ld j h, e) copied inc in
  let branch : (s {j}).pc ≡ cond (eqb (count s {j}) {capacity}) hi {start} = grind only ({why}, inc) in
  record {{ next = {j}; by = grind only ({pace}); more = not (eqb (count s {j}) {capacity})
         ; later = λ back. grind only (inc)
         ; again = λ back. record {{ live = live6; pc = grind only (branch, back)
             ; buffer = grind only ({why}); history = history; pos = grind only (h.pos, inc)
             ; ptr = grind only ({why}); zero = grind only ({why}); cap = grind only ({why})
             ; small = grind only (h.small, inc, back) }}
         ; done = λ done. record {{ live = live6; pc = grind only (branch, done)
             ; end_index = grind only (h.pos, inc, done)
             ; history = history; empty = λ lt. grind only (lt, done)
             ; size = grind only (h.small, inc) }} }}

pub progress : (s : ℕ → Cpu) (ld t : ℕ → ℕ) (gap : ℕ) → Flow code s ld t lo hi gap
    → (s 0).pc ≡ lo → (s 0).x 0 ≡ 0 → (s 0).x 2 % 4 ≡ 0
    → Result (Out s ld) t (t 0 + {7*(capacity+1)} * gap)
unfolding ticks
progress s ld t gap f pc x aligned =
  let a = enter s ld t gap f pc x aligned in
  let r = run (Head s ld) (Out s ld) (count s) t (7 * gap)
        (λ j h. visit s ld t gap f j h (vacant (ld j)) refl)
        {capacity} 7 a.0 {capacity} (λ k h. h.small) (grind only (a.1.0)) in
  record {{ index = r.index; reached = r.reached; by = grind only (r.by, a.1.1) }}
""")
    source = "\n".join(lines).replace("from core.Wait use Visit, Exit, wait", "")
    return source


if __name__ == "__main__":
    binary, out = map(Path, sys.argv[1:])
    image = binary.read_bytes()
    tool = os.getenv("RV", "riscv-none-elf-") + "objdump"
    asm = subprocess.check_output([tool, "-d", "-M", "no-aliases,numeric", binary.with_suffix(".elf")], text=True)
    insns = list(disassemble(asm, image))
    blocks = extract(insns, "uart_process")
    text = emit(blocks, 0x80009200, 256, 64)
    block = blocks[-1]
    lo, hi = block[0].pc, block[-1].pc + len(block[-1].raw)
    verify(text, image, lo, hi)
    (out / "Receive.antt").write_text(text)
    meta = dict(sha256=hashlib.sha256(image).hexdigest(), entry=hex(lo), end=hex(hi))
    meta["chain"] = chain(insns, image, out, lo)
    nm = os.getenv("RV", "riscv-none-elf-") + "nm"
    symbols = subprocess.check_output([nm, binary.with_suffix(".elf")], text=True)
    event, = [int(row.split()[0], 16) for row in symbols.splitlines() if row.endswith(" ot_ev")]
    meta["event"] = hex(event)
    meta["chain"] += dispatcher(insns, image, out, int(meta["chain"][-1]["entry"], 16), event)
    base, = [int(row.split()[0], 16) for row in symbols.splitlines() if row.endswith(" g_ble_ll_data")]
    meta["observe"] = observations(insns, meta["chain"], base + 20)
    meta["observe"]["restore"] = restore(insns, image, out)
    meta["observe"]["notify"] = notify(insns, image, out, event, base + 20)
    meta["observe"]["requeue"] = requeue(insns, image, out, event, base + 20)
    cfg = meta["observe"]
    sites = dict(put=cfg["notify"][-1], queue=cfg["queue"],
                 parserReturn=cfg["requeue"]["route"][0], radioReturn=cfg["notify"][0])
    (out / "Sites.antt").write_text("from Prim.Native.Nat use ℕ\n" + "".join(
        f"abbrev pub {name} : ℕ\n{name} = {value}\n" for name, value in sites.items()))
    enqueue(insns, image, out, meta["observe"], event)
    dequeue(insns, image, out, meta["observe"], event)
    (out.parent / "batch.json").write_text(json.dumps(meta, indent=2)+"\n")
