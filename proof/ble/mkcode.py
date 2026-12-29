#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Extract compiled RV32IMC machine code from a linked .bin into:
  1. Csa1Code.antt  — O(1) bit-packed halfword lookup `code-fixed` (TRUSTED: matches .bin sha256)
  2. Csa1Steps.antt — one machine-checked single-instruction lemma per reachable PC (UNTRUSTED: checked by AnTT)
"""
import hashlib, struct, sys
from pathlib import Path
sys.set_int_max_str_digits(0)

from verify_csa1 import fetch, sext

REACHABLE_PCS = [
    # ble_ll_conn_calc_dci (CSA #1 path + epilogue)
    0x00, 0x02, 0x04, 0x06, 0x08, 0x0a, 0x0c, 0x0e, 0x10, 0x14, 0x16,
    0x38, 0x3c, 0x3e, 0x42, 0x44, 0x48,
    0x4a, 0x4c, 0x4e, 0x50, 0x52, 0x54, 0x56, 0x58,
    0x5a, 0x5e, 0x62, 0x64, 0x68, 0x6c, 0x70, 0x74, 0x78, 0x7c,
    0x80, 0x82, 0x86, 0x8a, 0x8e, 0x90, 0x92, 0x96, 0x9a, 0x9c,
    0x9e, 0xa0, 0xa2, 0xa4,
    # ble_ll_utils_chan_map_remap
    0xa6, 0xa8, 0xaa, 0xac, 0xae, 0xb2, 0xb6, 0xba, 0xbc,
    0xbe, 0xc2, 0xc6, 0xca, 0xcc, 0xd0, 0xd2, 0xd4, 0xd8,
    0xdc, 0xde, 0xf8, 0xfc, 0xfe, 0x102,
]


def emit_step(pc, w, ilen):
    tag = f"{pc:03x}"
    opc = w & 0x7F
    rd = (w >> 7) & 0x1F
    f3 = (w >> 12) & 7
    rs1 = (w >> 15) & 0x1F
    rs2 = (w >> 20) & 0x1F
    f7 = (w >> 25) & 0x7F
    npc = pc + ilen

    lines = [
        f"pub def_{tag} : (st : Mach) → st.cpu.pc ≡ {pc} → defined code-fixed st.cpu ≡ true",
        "unfolding rv32-eval code-fixed",
        f"def_{tag} st hpc = ap (λ p. defined code-fixed (record st.cpu {{ pc = p }})) (sym hpc) ∙ refl"
        if False else f"def_{tag} st hpc = grind only (hpc)",
    ]

    if opc == 0x13:  # OP-IMM
        imm = sext(w >> 20, 12)
        imm_u = imm & 0xFFFFFFFF
        if f3 == 0:  # addi
            val = f"(st.cpu.x {rs1} + {imm_u}) % W" if rs1 != 0 else f"{imm_u}"
            extra_hyp = f"→ st.cpu.x 0 ≡ 0 " if rs1 == 0 else ""
            extra_arg = "hx0 " if rs1 == 0 else ""
            he = "(grind only (hpc, hx0))" if rs1 == 0 else f"(ap (λ p. core.Rv32.goto (core.Rv32.set st.cpu {rd} ({val})) ((p + {ilen}) % W)) hpc)"
            lines += [
                f"pub at_{tag} : (st : Mach) → st.cpu.pc ≡ {pc} {extra_hyp}→ RegStep st (exec1 code-fixed st) {npc} {rd} ({val})",
                "unfolding rv32-eval code-fixed",
                f"at_{tag} st hpc {extra_arg}= step-set-reg code-fixed st {pc} {w} {ilen} {npc} {rd} ({val}) hpc refl refl refl refl {he} refl (grind) (omega)",
            ]
        elif f3 == 7:  # andi
            val = f"bit_and (st.cpu.x {rs1}) {imm_u}"
            he = f"(ap (λ p. core.Rv32.goto (core.Rv32.set st.cpu {rd} ({val})) ((p + {ilen}) % W)) hpc)"
            lines += [
                f"pub at_{tag} : (st : Mach) → st.cpu.pc ≡ {pc} → st.cpu.x {rs1} < W → RegStep st (exec1 code-fixed st) {npc} {rd} ({val})",
                "unfolding rv32-eval code-fixed",
                f"at_{tag} st hpc lb = step-set-reg code-fixed st {pc} {w} {ilen} {npc} {rd} ({val}) hpc refl refl refl refl {he} refl (omega (native.Bits.bit_and-le_left (st.cpu.x {rs1}) {imm_u}, lb)) (omega)",
            ]
        elif f3 == 1:  # slli
            sh = rs2
            val = f"st.cpu.x {rs1} * 2 ^ {sh} % W"
            he = f"(ap (λ p. core.Rv32.goto (core.Rv32.set st.cpu {rd} ({val})) ((p + {ilen}) % W)) hpc)"
            lines += [
                f"pub at_{tag} : (st : Mach) → st.cpu.pc ≡ {pc} → RegStep st (exec1 code-fixed st) {npc} {rd} ({val})",
                "unfolding rv32-eval code-fixed",
                f"at_{tag} st hpc = step-set-reg code-fixed st {pc} {w} {ilen} {npc} {rd} ({val}) hpc refl refl refl refl {he} refl (grind) (omega)",
            ]
        elif f3 == 5 and f7 == 0:  # srli
            sh = rs2
            val = f"st.cpu.x {rs1} / 2 ^ {sh}"
            he = f"(ap (λ p. core.Rv32.goto (core.Rv32.set st.cpu {rd} ({val})) ((p + {ilen}) % W)) hpc)"
            lines += [
                f"pub at_{tag} : (st : Mach) → st.cpu.pc ≡ {pc} → st.cpu.x {rs1} < W → RegStep st (exec1 code-fixed st) {npc} {rd} ({val})",
                "unfolding rv32-eval code-fixed",
                f"at_{tag} st hpc lb = step-set-reg code-fixed st {pc} {w} {ilen} {npc} {rd} ({val}) hpc refl refl refl refl {he} refl (grind only (lb)) (omega)",
            ]
        else:
            raise NotImplementedError(f"OP-IMM 0x{pc:x}")
    elif opc == 0x33:  # OP / MULDIV
        if f7 == 0 and f3 == 0:  # add (or mv when rs1=0)
            val = f"(st.cpu.x {rs1} + st.cpu.x {rs2}) % W" if rs1 != 0 else f"st.cpu.x {rs2}"
            extra_hyp = f"→ st.cpu.x 0 ≡ 0 → st.cpu.x {rs2} < W " if rs1 == 0 else ""
            extra_arg = "hx0 lb " if rs1 == 0 else ""
            v_lt = "lb" if rs1 == 0 else "(grind)"
            he = "(grind only (hpc, hx0, lb))" if rs1 == 0 else f"(ap (λ p. core.Rv32.goto (core.Rv32.set st.cpu {rd} ({val})) ((p + {ilen}) % W)) hpc)"
            lines += [
                f"pub at_{tag} : (st : Mach) → st.cpu.pc ≡ {pc} {extra_hyp}→ RegStep st (exec1 code-fixed st) {npc} {rd} ({val})",
                "unfolding rv32-eval code-fixed",
                f"at_{tag} st hpc {extra_arg}= step-set-reg code-fixed st {pc} {w} {ilen} {npc} {rd} ({val}) hpc refl refl refl refl {he} refl {v_lt} (omega)",
            ]
        elif f7 == 0 and f3 == 1:  # sll
            val = f"st.cpu.x {rs1} * 2 ^ (st.cpu.x {rs2} % 32) % W"
            he = f"(ap (λ p. core.Rv32.goto (core.Rv32.set st.cpu {rd} ({val})) ((p + {ilen}) % W)) hpc)"
            lines += [
                f"pub at_{tag} : (st : Mach) → st.cpu.pc ≡ {pc} → RegStep st (exec1 code-fixed st) {npc} {rd} ({val})",
                "unfolding rv32-eval code-fixed",
                f"at_{tag} st hpc = step-set-reg code-fixed st {pc} {w} {ilen} {npc} {rd} ({val}) hpc refl refl refl refl {he} refl (grind) (omega)",
            ]
        elif f7 == 0 and f3 == 7:  # and
            val = f"bit_and (st.cpu.x {rs1}) (st.cpu.x {rs2})"
            he = f"(ap (λ p. core.Rv32.goto (core.Rv32.set st.cpu {rd} ({val})) ((p + {ilen}) % W)) hpc)"
            lines += [
                f"pub at_{tag} : (st : Mach) → st.cpu.pc ≡ {pc} → st.cpu.x {rs1} < W → RegStep st (exec1 code-fixed st) {npc} {rd} ({val})",
                "unfolding rv32-eval code-fixed",
                f"at_{tag} st hpc lb = step-set-reg code-fixed st {pc} {w} {ilen} {npc} {rd} ({val}) hpc refl refl refl refl {he} refl (omega (native.Bits.bit_and-le_left (st.cpu.x {rs1}) (st.cpu.x {rs2}), lb)) (omega)",
            ]
        elif f7 == 1 and f3 == 7:  # remu
            val = f"st.cpu.x {rs1} % st.cpu.x {rs2}"
            lines += [
                f"pub at_{tag} : (st : Mach) → st.cpu.pc ≡ {pc} → 0 < st.cpu.x {rs2} → st.cpu.x {rs1} < W → RegStep st (exec1 code-fixed st) {npc} {rd} ({val})",
                "unfolding rv32-eval code-fixed",
                f"at_{tag} st hpc pos lb = step-set-reg code-fixed st {pc} {w} {ilen} {npc} {rd} ({val}) hpc refl refl refl refl (grind only (hpc, pos)) refl (grind only (pos, lb)) (omega)",
            ]
        else:
            raise NotImplementedError(f"OP 0x{pc:x}")
    elif opc == 0x03:  # LOAD
        imm = sext(w >> 20, 12)
        imm_u = imm & 0xFFFFFFFF
        addr = f"(st.cpu.x {rs1} + {imm_u}) % W"
        if f3 == 4:  # lbu
            val = f"st.mem ({addr}) % 256"
            he = f"(ap (λ p. core.Rv32.goto (core.Rv32.set st.cpu {rd} (core.Rv32.loaded 4 ({addr}) (read-word st.mem (({addr}) / 4)))) ((p + {ilen}) % W)) hpc ∙ ap (λ v. core.Rv32.goto (core.Rv32.set st.cpu {rd} v) {npc}) (loaded-lbu st.mem ({addr})))"
            lines += [
                f"pub at_{tag} : (st : Mach) → st.cpu.pc ≡ {pc} → RegStep st (exec1 code-fixed st) {npc} {rd} ({val})",
                "unfolding rv32-eval code-fixed",
                f"at_{tag} st hpc = step-load code-fixed st {pc} {w} {ilen} {npc} {rd} ({addr}) 1 ({val}) hpc refl refl (grind) refl {he} refl (grind) (omega)",
            ]
        elif f3 == 2:  # lw
            val = f"read-word st.mem (({addr}) / 4)"
            he = f"(ap (λ p. core.Rv32.goto (core.Rv32.set st.cpu {rd} (core.Rv32.loaded 2 ({addr}) (read-word st.mem (({addr}) / 4)))) ((p + {ilen}) % W)) hpc ∙ ap (λ v. core.Rv32.goto (core.Rv32.set st.cpu {rd} v) {npc}) (loaded-lw st.mem ({addr}) al))"
            lines += [
                f"pub at_{tag} : (st : Mach) → st.cpu.pc ≡ {pc} → ({addr}) % 4 ≡ 0 → RegStep st (exec1 code-fixed st) {npc} {rd} ({val})",
                "unfolding rv32-eval code-fixed",
                f"at_{tag} st hpc al = step-load code-fixed st {pc} {w} {ilen} {npc} {rd} ({addr}) 4 ({val}) hpc refl refl (grind only (al)) refl {he} refl (read-word-lt st.mem (({addr}) / 4)) (omega)",
            ]
        else:
            raise NotImplementedError(f"LOAD 0x{pc:x}")
    elif opc == 0x23:  # STORE
        imm = sext(((w >> 25) << 5) | ((w >> 7) & 0x1F), 12)
        imm_u = imm & 0xFFFFFFFF
        addr = f"(st.cpu.x {rs1} + {imm_u}) % W"
        if f3 == 0:  # sb
            he = f"(ap (λ p. core.Rv32.goto st.cpu ((p + {ilen}) % W)) hpc)"
            lines += [
                f"pub at_{tag} : (st : Mach) → st.cpu.pc ≡ {pc} → StoreStep st (exec1 code-fixed st) {npc} ({addr}) 1 (st.cpu.x {rs2} % 256)",
                "unfolding rv32-eval code-fixed",
                f"at_{tag} st hpc = step-store code-fixed st {pc} {w} {ilen} {npc} ({addr}) 1 (st.cpu.x {rs2} % 256) hpc refl refl (grind) refl {he} (omega)",
            ]
        elif f3 == 2:  # sw
            he = f"(ap (λ p. core.Rv32.goto st.cpu ((p + {ilen}) % W)) hpc)"
            lines += [
                f"pub at_{tag} : (st : Mach) → st.cpu.pc ≡ {pc} → ({addr}) % 4 ≡ 0 → StoreStep st (exec1 code-fixed st) {npc} ({addr}) 4 (st.cpu.x {rs2} % W)",
                "unfolding rv32-eval code-fixed",
                f"at_{tag} st hpc al = step-store code-fixed st {pc} {w} {ilen} {npc} ({addr}) 4 (st.cpu.x {rs2} % W) hpc refl refl (grind only (al)) refl {he} (omega)",
            ]
        else:
            raise NotImplementedError(f"STORE 0x{pc:x}")
    elif opc == 0x6F:  # JAL / J
        imm = sext((((w >> 31) & 1) << 20) | (((w >> 12) & 0xFF) << 12) | (((w >> 20) & 1) << 11) | (((w >> 21) & 0x3FF) << 1), 21)
        tgt = (pc + imm) & 0xFFFFFFFF
        if rd == 0:
            lines += [
                f"pub at_{tag} : (st : Mach) → st.cpu.pc ≡ {pc} → PcStep st (exec1 code-fixed st) {tgt}",
                "unfolding rv32-eval code-fixed",
                f"at_{tag} st hpc = step-pc code-fixed st {pc} {w} {ilen} {tgt} hpc refl refl refl refl (grind only (hpc)) (omega)",
            ]
        else:
            lines += [
                f"pub at_{tag} : (st : Mach) → st.cpu.pc ≡ {pc} → RegStep st (exec1 code-fixed st) {tgt} {rd} {npc}",
                "unfolding rv32-eval code-fixed",
                f"at_{tag} st hpc = step-set-reg code-fixed st {pc} {w} {ilen} {tgt} {rd} {npc} hpc refl refl refl refl (grind only (hpc)) refl (omega) (omega)",
            ]
    elif opc == 0x67:  # JALR (ret: jr ra)
        assert rd == 0 and (w >> 20) == 0
        lines += [
            f"pub at_{tag} : (st : Mach) → st.cpu.pc ≡ {pc} → st.cpu.x {rs1} < W → st.cpu.x {rs1} % 2 ≡ 0 → PcStep st (exec1 code-fixed st) (st.cpu.x {rs1})",
            "unfolding rv32-eval code-fixed",
            f"at_{tag} st hpc lb ev = step-pc code-fixed st {pc} {w} {ilen} (st.cpu.x {rs1}) hpc refl refl refl refl (grind only (lb, ev)) lb",
        ]
    elif opc == 0x63:  # BRANCH
        imm = sext((((w >> 31) & 1) << 12) | (((w >> 7) & 1) << 11) | (((w >> 25) & 0x3F) << 5) | (((w >> 8) & 0xF) << 1), 13)
        tgt = (pc + imm) & 0xFFFFFFFF
        if f3 == 0: cond_expr = f"eqb (st.cpu.x {rs1}) (st.cpu.x {rs2})"
        elif f3 == 1: cond_expr = f"not (eqb (st.cpu.x {rs1}) (st.cpu.x {rs2}))"
        elif f3 == 7: cond_expr = f"not (ltb (st.cpu.x {rs1}) (st.cpu.x {rs2}))"
        else: raise NotImplementedError(f"BRANCH f3={f3} at 0x{pc:x}")
        lines += [
            f"pub at_{tag} : (st : Mach) → st.cpu.pc ≡ {pc} → PcStep st (exec1 code-fixed st) (cond ({cond_expr}) {tgt} {npc})",
            "unfolding rv32-eval code-fixed",
            f"at_{tag} st hpc = step-pc code-fixed st {pc} {w} {ilen} (cond ({cond_expr}) {tgt} {npc}) hpc refl refl refl refl (grind only (hpc)) (grind)",
        ]
    else:
        raise NotImplementedError(f"opc 0x{opc:02x} at 0x{pc:x}")
    return "\n".join(lines) + "\n"


def main():
    bin_path = Path(sys.argv[1])
    out_dir = Path(sys.argv[2])
    raw = bin_path.read_bytes()
    sha = hashlib.sha256(raw).hexdigest()
    n_bytes = min(len(raw), 0x104)
    assert n_bytes % 2 == 0
    hws = [struct.unpack_from("<H", raw, 2 * i)[0] for i in range(n_bytes // 2)]
    packed = sum(h << (16 * i) for i, h in enumerate(hws))
    (out_dir / "Csa1Code.antt").write_text(f"""-- Generated from {bin_path.name} (sha256: {sha}, {n_bytes} bytes = {len(hws)} RV32IMC halfwords).
from Prim.Native.Nat use ℕ, ◌%◌, ◌*◌, ◌/◌, ◌^◌

unfoldable pub code-fixed : ℕ → ℕ
code-fixed k = {packed} / 2 ^ (16 * k) % 2 ^ 16
""")

    step_code = f"""-- Generated from {bin_path.name} (sha256: {sha}).
-- One machine-checked single-instruction lemma per reachable PC (untrusted: checked by AnTT against Rv32.antt).
from Prim.Native.Nat use bit_and, ℕ, ◌%◌, ◌*◌, ◌+◌, ◌/◌, ◌<◌, ◌^◌
from native.Bool use eqb, ltb
from std.Bool use cond, not, true
from std.Path use ap, refl, ◌≡◌, ◌∙◌
from core.Csa1Code use code-fixed
from core.Rv32 use W, defined
from core.Rv32Run use Mach, PcStep, RegStep, StoreStep, exec1, loaded-lbu, loaded-lw, read-word, rv32-eval, step-load, step-pc, step-set-reg, step-store

read-word-lt : (mem : ℕ → ℕ) (w : ℕ) → read-word mem w < W
unfolding read-word
read-word-lt mem w = omega

"""
    for pc in REACHABLE_PCS:
        w, ilen = fetch(raw, pc)
        step_code += emit_step(pc, w, ilen) + "\n"
    (out_dir / "Csa1Steps.antt").write_text(step_code)
    print(f"wrote Csa1Code.antt + Csa1Steps.antt ({len(REACHABLE_PCS)} instructions, sha256 {sha[:16]}...)")


if __name__ == "__main__":
    main()
