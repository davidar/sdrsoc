# SPDX-License-Identifier: MIT
"""Check the list operations inside interrupt-masked firmware regions."""
from generate import HEADER, UNFOLD, literal, steps
from verify_bytes import verify


def enqueue(insns, image, out, cfg, event):
    start = cfg["put"]
    block = [i for i in insns if start <= i.pc < start + 24]
    end = block[-1].pc + len(block[-1].raw)
    queue = cfg["queue"]
    if len(block) != 9 or end != start + 24:
        raise ValueError("changed put layout")
    lines = [HEADER.replace("from core.Wait use Visit, Exit, wait", ""), f"""
unfoldable pub code : ℕ → ℕ
code i = {literal(block)}
abbrev lo : ℕ
lo = {start}
abbrev hi : ℕ
hi = {end}

pub record Inputs (s : ℕ → Cpu) : Type 0 where
  pub pc : (s 0).pc ≡ lo
  pub x : (s 0).x 0 ≡ 0
  pub event : (s 0).x 8 ≡ {event}
  pub queue : (s 0).x 9 ≡ {queue}

pub duplicate : (s : ℕ → Cpu) (ld t : ℕ → ℕ) (gap : ℕ) → Flow code s ld t lo hi gap
    → Inputs s → eqb (ld 0 % 256) 0 ≡ false
    → (access code (s 0) ≡ load {event} 1) × (access code (s 1) ≡ Rv32.none) × ((s 2).pc ≡ hi) × (t 2 ≤ t 0 + 2 * gap)
{UNFOLD}duplicate s ld t gap f h busy =
  let init : active s lo hi 0 ≡ true = refl in"""]
    facts = ["h.pc", "h.x", "h.event", "h.queue"]
    _, why, pace = steps(lines, block[:2], "0", facts+["busy"], "init")
    lines.append(f"""  (grind only (h.pc, h.event), grind only (p1), grind only ({why}), grind only ({pace}))

pub record Appended (s : ℕ → Cpu) (ld t : ℕ → ℕ) (gap : ℕ) : Type 0 where
  pub flag : access code (s 0) ≡ load {event} 1
  pub mark : access code (s 3) ≡ store {event} 1 1
  pub last : access code (s 4) ≡ load {queue+4} 4
  pub clear : access code (s 5) ≡ store {event+12} 4 0
  pub link : access code (s 6) ≡ store (ld 4) 4 {event}
  pub tail : access code (s 8) ≡ store {queue+4} 4 {event+12}
  pub pc : (s 9).pc ≡ hi
  pub by : t 9 ≤ t 0 + 9 * gap

pub append : (s : ℕ → Cpu) (ld t : ℕ → ℕ) (gap : ℕ) → Flow code s ld t lo hi gap
    → Inputs s → ld 0 % 256 ≡ 0 → ld 4 % 4 ≡ 0 → ld 4 < W
    → Appended s ld t gap
{UNFOLD}append s ld t gap f h free aligned word =
  let init : active s lo hi 0 ≡ true = refl in""")
    regs = {0: 0, 8: event, 9: queue}
    _, why, pace = steps(lines, block, "0", facts+["free"], "init",
                         {3: {**regs, 15: 1}, 6: {**regs, 15: "ld 4"}}, ("aligned", "word"))
    lines.append(f"""  record {{ flag = grind only (h.pc, h.event)
         ; mark = grind only (p3, at3x8, at3x15)
         ; last = grind only (p3, d3, p4, at3x9)
         ; clear = grind only (p3, d3, p4, d4, p5, at3x8, at3x9, at3x0)
         ; link = grind only (p6, at6x15, at6x8, word)
         ; tail = grind only ({why})
         ; pc = grind only ({why}); by = grind only ({pace}) }}
""")
    source = "\n".join(lines)
    verify(source, image, start, end)
    (out / "Enqueue.antt").write_text(source)


def dequeue(insns, image, out, cfg, event):
    """Show how a selected head is removed for either shape of the tail."""
    start, queue = cfg["pop"], cfg["queue"]
    block = [i for i in insns if start <= i.pc < start + 16]
    if len(block) != 7 or block[-1].pc + len(block[-1].raw) != start + 16:
        raise ValueError("changed pop layout")
    lines = [HEADER.replace("from core.Wait use Visit, Exit, wait", ""), f"""
unfoldable pub code : ℕ → ℕ
code i = {literal(block)}
abbrev lo : ℕ
lo = {start}
abbrev hi : ℕ
hi = {start+16}
"""]
    for name, last in [("singleton", True), ("multiple", False)]:
        path = block if last else block[:5] + block[6:]
        n = len(path)
        reset = f"  pub reset : access code (s 5) ≡ store {queue+4} 4 {queue}" if last else ""
        lines.append(f"""
pub record Pop{n} (s : ℕ → Cpu) (ld t : ℕ → ℕ) (gap : ℕ) : Type 0 where
  pub head : access code (s 0) ≡ load {queue} 4
  pub next : access code (s 2) ≡ load {event+12} 4
  pub move : access code (s 3) ≡ store {queue} 4 (ld 2 % W)
{reset}
  pub clear : access code (s {n-1}) ≡ store {event} 1 0
  pub pc : (s {n}).pc ≡ hi
  pub chosen : (s {n}).x 9 ≡ {event}
  pub by : t {n} ≤ t 0 + {n} * gap

pub {name} : (s : ℕ → Cpu) (ld t : ℕ → ℕ) (gap : ℕ) → Flow code s ld t lo hi gap
    → (s 0).pc ≡ lo → (s 0).x 0 ≡ 0 → (s 0).x 8 ≡ {queue}
    → ld 0 ≡ {event} → eqb (ld 2) 0 ≡ {'true' if last else 'false'} → Pop{n} s ld t gap
{UNFOLD}{name} s ld t gap f pc x q head tail =
  let init : active s lo hi 0 ≡ true = refl in""")
        _, why, pace = steps(lines, path, "0", ["pc", "x", "q", "head", "tail"], "init",
                             {3: {0: 0, 8: queue, 9: event, 15: "ld 2"}}, ("tail",))
        repair = f"; reset = grind only ({why})" if last else ""
        lines.append(f"""  record {{ head = grind only (pc, q)
         ; next = grind only (pc, q, head, d0, p1, d1, p2)
         ; move = grind only (p3, at3x8, at3x15)
         {repair}
         ; clear = grind only ({why}); pc = grind only ({why})
         ; chosen = grind only ({why}); by = grind only ({pace}) }}
""")
    source = "\n".join(lines)
    verify(source, image, start, start+16)
    (out / "Dequeue.antt").write_text(source)
