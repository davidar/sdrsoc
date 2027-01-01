# SPDX-License-Identifier: MIT
"""Recognise small polling loops and emit independently checkable RV32 proofs."""
import argparse
from collections import Counter
import hashlib
import json
import re
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

import calls


@dataclass(frozen=True)
class Insn:
    pc: int
    raw: bytes
    op: str
    args: list[str]
    symbol: str


def disassemble(text, image):
    symbol = ""
    for line in text.splitlines():
        label = re.fullmatch(r"[0-9a-f]+ <(.+)>:", line)
        if label:
            symbol = label[1]
        m = re.match(r"\s*([0-9a-f]+):\s+([0-9a-f]{4}(?:[0-9a-f]{4})?)\s+(\S+)(?:\s+(\S+))?", line)
        if not m:
            continue
        pc = int(m[1], 16)
        raw = bytes.fromhex(m[2])[::-1]
        if image[pc:pc + len(raw)] != raw:
            raise ValueError(f"ELF and zero-based binary disagree at {pc:#x}")
        yield Insn(pc, raw, m[3].removeprefix("c."), m[4].split(",") if m[4] else [], symbol)


def loops(insns):
    by_pc = {i.pc: i for i in insns}
    for branch in by_pc.values():
        if branch.op not in ("beqz", "bnez", "beq", "bne"):
            continue
        target = int(branch.args[-1], 16)
        if target >= branch.pc or target not in by_pc:
            continue
        load = by_pc[target]
        if load.op != "lw":
            continue
        body = [load]
        mid = by_pc.get(target + len(load.raw))
        if mid and mid.op == "andi":
            body.append(mid)
        if body[-1].pc + len(body[-1].raw) == branch.pc:
            yield body + [branch]


HEADER = """-- Generated from the linked image. The control flow is checked by RV32.step.
from Prim.Native.Nat use bit_and, suc, ℕ, ◌%◌, ◌/◌, ◌+◌, ◌*◌, ◌<◌, ◌≤◌
from native.Bool use eqb, ltb
from std.Bool use Bool, cond, false, true, not
from std.Path use refl, ◌≡◌
from core.Slice use Flow, access, active
from core.Wait use Visit, Exit, wait
from core.Rv32 use Cpu, W, act, defined, fetch, load, step, store
use core.Rv32
use core.Base
"""


UNFOLD = """unfolding active code step fetch Rv32.expand Rv32.r_type Rv32.i_type Rv32.sw_type Rv32.j_type Rv32.b_type
  Rv32.legal Rv32.misaligned Rv32.exec act defined Rv32.unspecified Rv32.counter
  Rv32.is_alu Rv32.is_base Rv32.reads_0 Rv32.alu Rv32.shift Rv32.muldiv Rv32.loaded
  Rv32.taken Rv32.imm_s Rv32.imm_b Rv32.imm_j Rv32.imm_u Rv32.set Base.elem
"""


def steps(lines, block, j, facts, live, checkpoints=None, keep=()):
    """Generate one proof step for each instruction. The kernel derives the PCs."""
    ticks = []
    pc = facts[0]
    for k in range(len(block)):
        if live is None:
            lines.append(f"  let live{k} : {j} < {len(block)} = omega in")
        else:
            lines.append(f"  let live{k} : active s lo hi (suc {j}) ≡ true = grind only ({pc}, {live}) in")
        args = f"{j} live{k} (grind only ({pc}))"
        lines.append(f"  let d{k} = f.advance {args} in")
        lines.append(f"  let t{k} = f.pace {args} in")
        ticks.extend([f"t{k}.0", f"t{k}.1"])
        facts.append(f"d{k}")
        j = f"(suc {j})"
        if live is not None:
            live = f"live{k}"
        if k + 1 < len(block):
            pc = f"p{k+1}"
            lines.append(f"  let {pc} : (s {j}).pc ≡ {block[k+1].pc} = grind only ({', '.join(facts)}) in")
            facts.append(pc)
            if checkpoints and k+1 in checkpoints:
                # Prove intermediate register facts, then discard earlier steps.
                saved = [pc]
                for reg, value in checkpoints[k+1].items():
                    name = f"at{k+1}x{reg}"
                    lines.append(f"  let {name} : (s {j}).x {reg} ≡ {value} = grind only ({', '.join(facts)}) in")
                    saved.append(name)
                facts = saved + list(keep)
    return j, ", ".join(facts), ", ".join(ticks)


def literal(block):
    entry = block[0].pc
    data = b"".join(i.raw for i in block)
    code = "0"
    for off in reversed(range(0, len(data), 2)):
        half = int.from_bytes(data[off:off+2], "little")
        code = f"cond (eqb i {(entry+off)//2}) {half} ({code})"
    return code


def emit(prefix, body, contract):
    first, last = body[0], body[-1]
    start, end = first.pc, last.pc + len(last.raw)
    n = len(body)
    addr = int(contract["address"], 0)
    pointer = re.fullmatch(r"0\(x(\d+)\)", first.args[1])
    if not pointer:
        raise ValueError(f"unsupported load offset at {start:#x}")
    reg = int(pointer[1])
    if not reg or addr % 4:
        raise ValueError("need aligned status and nonzero pointer register")
    # The contract dictates the exit test, independently of the branch bytes.
    mask = contract.get("mask")
    if contract.get("provider") not in (None, "room"):
        raise ValueError("unknown hardware provider")
    if contract["ready"] != "nonzero" and (not isinstance(mask, int) or not 0 < mask < 2**32):
        raise ValueError("expected nonzero 32-bit mask")
    retry = {"nonzero": "eqb v 0", "set": f"eqb (bit_and v {mask}) 0",
             "clear": f"not (eqb (bit_and v {mask}) 0)"}[contract["ready"]]
    entry = prefix[0].pc
    size = len(prefix)
    span = max(size, n)
    code = literal(prefix + body)
    saved = """  pub link : (s j).x 1 ≡ (s 0).x 1
  pub arg : (s j).x 10 ≡ (s 0).x 10""" if "tail" in contract else ""
    def keep(why):
        if not saved:
            return ""
        return f"; link = grind only ({why}); arg = grind only ({why})"
    lines = [HEADER]
    if contract.get("provider") == "room":
        if addr != 0x80003004 or contract["ready"] != "nonzero":
            raise ValueError("wrong command space contract")
        lines.append("from core.Bus use Port, Presented, Delivery, deliver")
        lines.append("from core.Drain use Quiet, Fifo, room\nfrom core.Refine use ResetThenRun")
    lines.append(f"""
unfoldable pub code : ℕ → ℕ
code i = {code}

abbrev lo : ℕ
lo = {entry}
abbrev hi : ℕ
hi = {end}

abbrev retry : ℕ → Bool
retry v = {retry}

pub record Head (s : ℕ → Cpu) (j : ℕ) : Type 0 where
  pub live : active s lo hi j ≡ true
  pub pc : (s j).pc ≡ {start}
  pub ptr : (s j).x {reg} ≡ {addr}
  pub zero : (s j).x 0 ≡ 0

{saved}
pub record Out (s : ℕ → Cpu) (j : ℕ) : Type 0 where
  pub live : active s lo hi j ≡ true
  pub pc : (s j).pc ≡ {end}
{saved}

abbrev pub Ready : (ℕ → Cpu) → (ℕ → ℕ) → (ℕ → ℕ) → ℕ → Type 0
Ready s ld t delay = (j : ℕ) → active s lo hi j ≡ true → access code (s j) ≡ load {addr} 4
    → t 0 + delay ≤ t j → retry (ld j) ≡ false

visit : (s : ℕ → Cpu) (ld t : ℕ → ℕ) (gap delay : ℕ)
    → Flow code s ld t lo hi gap → Ready s ld t delay
    → (j : ℕ) → Head s j → Visit (Head s) (Out s) t (t 0 + delay) ({span} * gap) j
{UNFOLD}visit s ld t gap delay f ready j h =
  let read : access code (s j) ≡ load {addr} 4 = grind only (h.pc, h.ptr) in""")
    j, why, pace = steps(lines, body, "j", ["h.pc", "h.ptr", "h.zero"], "h.live")
    preserve = keep(why + ", h.link, h.arg")
    lines.append(f"""  let dest : (s {j}).pc ≡ cond (retry (ld j)) {start} {end} = grind only ({why}) in
  record {{ next = {j}; later = omega; tick = grind only ({pace}); by = grind only ({pace})
         ; retry = retry (ld j)
         ; again = λ back. record {{ live = live{n-1}; pc = grind only (dest, back); ptr = grind only ({why}); zero = grind only ({why}) {preserve} }}
         ; early = λ back. before read back (ltb (t j) (t 0 + delay)) refl
         ; leave = λ done. record {{ live = live{n-1}; pc = grind only (dest, done) {preserve} }} }}
  where
    before : access code (s j) ≡ load {addr} 4 → retry (ld j) ≡ true
        → (b : Bool) → ltb (t j) (t 0 + delay) ≡ b → t j < t 0 + delay
    before r back true e = grind
    before r back false e = grind only (back, ready j h.live r (grind only (e)))

enter : (s : ℕ → Cpu) (ld t : ℕ → ℕ) (gap : ℕ) → Flow code s ld t lo hi gap
    → (s 0).pc ≡ lo → (s 0).x 0 ≡ 0 → (Head s {size}) × ((t 0 ≤ t {size}) × (t {size} ≤ t 0 + {size} * gap))
{UNFOLD}enter s ld t gap f pc x =
  let init : active s lo hi 0 ≡ true = refl in""")
    _, why, pace = steps(lines, prefix, "0", ["pc", "x"], "init")
    lines.append(f"""  (record {{ live = live{size-1}; pc = grind only ({why})
          ; ptr = grind only ({why}); zero = grind only ({why}) {keep(why)} }},
    (grind only ({pace}), grind only ({pace})))

pub progress : (s : ℕ → Cpu) (ld t : ℕ → ℕ) (gap delay : ℕ)
    → Flow code s ld t lo hi gap → (s 0).pc ≡ lo → (s 0).x 0 ≡ 0 → Ready s ld t delay
    → Exit (Out s) t (t 0 + delay + {span} * gap + {span} * gap)
progress s ld t gap delay f pc x ready =
  let a = enter s ld t gap f pc x in
  wait (Head s) (Out s) t (t 0 + delay) ({span} * gap)
    (visit s ld t gap delay f ready) delay {size} a.0 (grind only (a.1.0)) (grind only (a.1.1))
""")
    if contract.get("provider") == "room":
        lines.append(f"""pub hardware : (σ : ℕ → ℕ) (xs : ℕ → ℕ → ℕ) → ResetThenRun σ xs
    → (s : ℕ → Cpu) (ld t space : ℕ → ℕ) (gap : ℕ)
    → Flow code s ld t lo hi gap → (s 0).pc ≡ lo → (s 0).x 0 ≡ 0 → Quiet σ xs (t 0)
    → ((j : ℕ) → active s lo hi j ≡ true → access code (s j) ≡ load {addr} 4 → Fifo σ xs space (t 0) (t j))
    → ((j : ℕ) → active s lo hi j ≡ true → access code (s j) ≡ load {addr} 4 → ld j ≡ space (t j))
    → Exit (Out s) t (t 0 + 68 + {span} * gap + {span} * gap)
hardware σ xs rr s ld t space gap f pc x quiet fifo bus =
  progress s ld t gap 68 f pc x (λ j live r late.
    let pos = room σ xs rr space (t 0) (t j) quiet (fifo j live r) late in
    grind only (pos, bus j live r))
""")
    return "\n".join(lines)


def generate(elf, binary, contracts, out, objdump):
    image = binary.read_bytes()
    asm = subprocess.check_output([objdump, "-d", "-M", "no-aliases,numeric", elf], text=True)
    sites = []
    insns = list(disassemble(asm, image))
    prior = {i.pc + len(i.raw): i for i in insns}
    for body in loops(insns):
        first = body[0]
        module = f"Loop{first.pc:x}"
        site = dict(symbol=first.symbol, pc=hex(first.pc), instructions=len(body),
                    raw=b"".join(i.raw for i in body).hex())
        sites.append(site)
        if first.symbol not in contracts:
            continue
        contract = contracts[first.symbol]
        prefix = []
        pc = first.pc
        while len(prefix) < 8 and pc in prior and prior[pc].symbol == first.symbol:
            ins = prior[pc]
            prefix.insert(0, ins)
            if ins.op == "lui" and first.args[1] == f"0({ins.args[0]})":
                break
            pc = ins.pc
        else:
            raise ValueError(f"no nearby pointer setup at {first.pc:#x}")
        site.update(entry=hex(prefix[0].pc), setup=b"".join(i.raw for i in prefix).hex())
        source = emit(prefix, body, contract)
        if "tail" in contract:
            end = body[-1].pc + len(body[-1].raw)
            direct, tail = calls.discover(insns, prefix[0].pc, end, contract)
            source += calls.emit(direct, tail, contract, max(len(prefix), len(body)), UNFOLD, literal)
            if contract.get("provider") == "room":
                source += calls.delivery(tail, contract, max(len(prefix), len(body)), UNFOLD)
                site["send"] = f"core.{module}.send"
            site.update(tail_end=hex(tail[-1].pc + len(tail[-1].raw)),
                        calls=[dict(pc=hex(i.pc), after=hex(i.pc + len(i.raw)), caller=i.symbol,
                                    resume="x1" if i.args[0] == "x0" else hex(i.pc + len(i.raw)),
                                    goal=f"core.{module}.call{i.pc:x}") for i in direct])
        (out / (module + ".antt")).write_text(source)
        goal = "hardware" if contract.get("provider") == "room" else "progress"
        site.update(module=module, goal=f"core.{module}.{goal}", contract=contract,
                    base=first.args[1], exit=hex(body[-1].pc + len(body[-1].raw)))
    back_edges = sum(i.op in ("beqz", "bnez", "beq", "bne", "bge", "bgeu", "blt", "bltu")
                     and int(i.args[-1], 16) <= i.pc for i in insns)
    report = dict(backward_conditional_branches=back_edges, sha256=hashlib.sha256(image).hexdigest(), sites=sites)
    (out.parent / "loops.json").write_text(json.dumps(report, indent=2) + "\n")
    counts = Counter(s["symbol"] for s in sites)
    missing = {key for key, cfg in contracts.items() if counts[key] < cfg.get("minimum", 1)}
    if missing or not contracts:
        raise ValueError(f"missing polling sites for contracts {sorted(missing)}")
    print(f"{len(sites)} matching loops among {back_edges} backward conditional branches", file=sys.stderr)
    with (out / "Lib.antt").open("a") as lib:
        print("pub mod Wait\npub mod Slice", file=lib)
        for site in sites:
            if "module" in site:
                print("pub mod", site["module"], file=lib)
                print(site["goal"])
                if "send" in site:
                    print(site["send"])
                for call in site.get("calls", []):
                    print(call["goal"])


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("binary", type=Path)
    p.add_argument("out", type=Path)
    p.add_argument("--objdump", default="riscv-none-elf-objdump")
    p.add_argument("--contracts", type=Path, default=Path(__file__).with_name("contracts.json"))
    a = p.parse_args()
    generate(a.binary.with_suffix(".elf"), a.binary, json.loads(a.contracts.read_text()), a.out, a.objdump)
