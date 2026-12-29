#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Symbolic RV32IMC verifier for compiled Apache NimBLE ble_ll_conn_calc_dci (CSA #1)
against Bluetooth Core Specification v5.4, Vol 6, Part B, §4.5.8.2.

Reads the actual compiled RV32IMC binary (.bin), decodes its 16-bit and 32-bit instructions,
symbolically executes ble_ll_conn_calc_dci(conn, latency=1) with symbolic (last_unmapped, hop_inc, chan_map)
into a word-level circuit, and asks CaDiCaL whether ANY valid Core Spec input violates §4.5.8.2:
  - SAT   -> prints the exact counterexample and replays it on the RV32IMC binary!
  - UNSAT -> proves conformance across all 37 * 12 * (2^37 - 38) ~= 6.1e13 valid inputs!
"""
import argparse, os, struct, subprocess, sys, tempfile, time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from btor2 import Circuit
from prove import Blast

CADICAL = os.environ.get("CADICAL", "cadical")
CONN_BASE = 0x1000   # symbolic struct ble_ll_conn_sm base address
STACK_TOP = 0x2000   # concrete stack pointer
RET_PC    = 0xDEAD0  # sentinel return address


# ---- RV32IMC decoder (16-bit compressed -> 32-bit, matching proof/src/Rv32.antt) ----

def sext(v, bits):
    return v - (1 << bits) if (v >> (bits - 1)) & 1 else v


def expand_c(h):
    """Expand a 16-bit RV32C instruction to its 32-bit RV32IM equivalent."""
    op = h & 3
    f3 = (h >> 13) & 7
    def b(i): return (h >> i) & 1
    def bits(hi, lo): return (h >> lo) & ((1 << (hi - lo + 1)) - 1)
    def enc_i(imm, rs1, fn3, rd, opc): return ((imm & 0xFFF) << 20) | (rs1 << 15) | (fn3 << 12) | (rd << 7) | opc
    def enc_s(imm, rs2, rs1, fn3, opc): return (((imm >> 5) & 0x7F) << 25) | (rs2 << 20) | (rs1 << 15) | (fn3 << 12) | ((imm & 0x1F) << 7) | opc
    def enc_r(fn7, rs2, rs1, fn3, rd, opc): return (fn7 << 25) | (rs2 << 20) | (rs1 << 15) | (fn3 << 12) | (rd << 7) | opc
    def enc_b(imm, rs2, rs1, fn3):
        return (((imm >> 12) & 1) << 31) | (((imm >> 5) & 0x3F) << 25) | (rs2 << 20) | (rs1 << 15) | (fn3 << 12) | (((imm >> 1) & 0xF) << 8) | (((imm >> 11) & 1) << 7) | 0x63
    def enc_j(imm, rd):
        return (((imm >> 20) & 1) << 31) | (((imm >> 1) & 0x3FF) << 21) | (((imm >> 11) & 1) << 20) | (((imm >> 12) & 0xFF) << 12) | (rd << 7) | 0x6F

    if op == 0:
        if f3 == 2:  # c.lw
            imm = (b(6) << 2) | (bits(12, 10) << 3) | (b(5) << 6)
            return enc_i(imm, 8 + bits(9, 7), 2, 8 + bits(4, 2), 0x03)
        if f3 == 6:  # c.sw
            imm = (b(6) << 2) | (bits(12, 10) << 3) | (b(5) << 6)
            return enc_s(imm, 8 + bits(4, 2), 8 + bits(9, 7), 2, 0x23)
    elif op == 1:
        rd = bits(11, 7)
        if f3 == 0:  # c.addi
            imm = sext((b(12) << 5) | bits(6, 2), 6)
            return enc_i(imm, rd, 0, rd, 0x13)
        if f3 in (1, 5):  # c.jal / c.j
            imm = sext((b(12) << 11) | (b(8) << 10) | (bits(10, 9) << 8) | (b(6) << 7) | (b(7) << 6) | (b(2) << 5) | (b(11) << 4) | (bits(5, 3) << 1), 12)
            return enc_j(imm, 1 if f3 == 1 else 0)
        if f3 == 2:  # c.li
            imm = sext((b(12) << 5) | bits(6, 2), 6)
            return enc_i(imm, 0, 0, rd, 0x13)
        if f3 == 3 and rd == 2:  # c.addi16sp
            imm = sext((b(12) << 9) | (bits(4, 3) << 7) | (b(5) << 6) | (b(2) << 5) | (b(6) << 4), 10)
            return enc_i(imm, 2, 0, 2, 0x13)
        if f3 == 4:
            sub = bits(11, 10); rdp = 8 + bits(9, 7)
            if sub == 0:  # c.srli
                return enc_i(bits(6, 2), rdp, 5, rdp, 0x13)
            if sub == 2:  # c.andi
                return enc_i(sext((b(12) << 5) | bits(6, 2), 6), rdp, 7, rdp, 0x13)
            if sub == 3 and b(12) == 0 and bits(6, 5) == 3:  # c.and
                return enc_r(0, 8 + bits(4, 2), rdp, 7, rdp, 0x33)
        if f3 in (6, 7):  # c.beqz / c.bnez
            imm = sext((b(12) << 8) | (bits(6, 5) << 6) | (b(2) << 5) | (bits(11, 10) << 3) | (bits(4, 3) << 1), 9)
            return enc_b(imm, 0, 8 + bits(9, 7), 0 if f3 == 6 else 1)
    elif op == 2:
        rd = bits(11, 7); rs2 = bits(6, 2)
        if f3 == 0:  # c.slli
            return enc_i(rs2, rd, 1, rd, 0x13)
        if f3 == 2:  # c.lwsp
            imm = (bits(3, 2) << 6) | (b(12) << 5) | (bits(6, 4) << 2)
            return enc_i(imm, 2, 2, rd, 0x03)
        if f3 == 4:
            if b(12) == 0:
                if rs2 == 0: return enc_i(0, rd, 0, 0, 0x67)  # c.jr
                return enc_r(0, rs2, 0, 0, rd, 0x33)          # c.mv
            else:
                if rs2 == 0 and rd != 0: return enc_i(0, rd, 0, 1, 0x67)  # c.jalr
                return enc_r(0, rs2, rd, 0, rd, 0x33)         # c.add
        if f3 == 6:  # c.swsp
            imm = (bits(8, 7) << 6) | (bits(12, 9) << 2)
            return enc_s(imm, rs2, 2, 2, 0x23)
    raise NotImplementedError(f"compressed instruction 0x{h:04x}")


def fetch(code, pc):
    h0 = struct.unpack_from("<H", code, pc)[0]
    if (h0 & 3) != 3:
        return expand_c(h0), 2
    h1 = struct.unpack_from("<H", code, pc + 2)[0]
    return (h1 << 16) | h0, 4


# ---- Word-level symbolic circuit builder ----

class Sym:
    def __init__(self):
        self.c = Circuit()
        self.seen = {}

    def _add(self, w, *nd):
        k = (w,) + nd
        if k not in self.seen:
            self.seen[k] = self.c.add(w, *nd)
        return self.seen[k]

    def inp(self, w):
        k = self.c.n_inputs
        self.c.n_inputs += 1
        return self._add(w, "input", w, k)

    def k(self, w, v): return self._add(w, "const", w, v & ((1 << w) - 1))
    def is_k(self, n): return self.c.nodes[n][0] == "const"
    def kval(self, n): return self.c.nodes[n][2]
    def width(self, n): return self.c.width[n]

    def zext(self, a, w):
        wa = self.width(a)
        if wa == w: return a
        assert wa < w
        if self.is_k(a): return self.k(w, self.kval(a))
        return self._add(w, "concat", wa, self.k(w - wa, 0), a)

    def sl(self, a, hi, lo):
        if lo == 0 and hi == self.width(a) - 1: return a
        if self.is_k(a): return self.k(hi - lo + 1, self.kval(a) >> lo)
        return self._add(hi - lo + 1, "slice", a, hi, lo)

    def concat(self, a, b):
        wb = self.width(b)
        if self.is_k(a) and self.is_k(b): return self.k(self.width(a) + wb, (self.kval(a) << wb) | self.kval(b))
        return self._add(self.width(a) + wb, "concat", wb, a, b)

    def bit(self, a, i): return self.sl(a, i, i)
    def eq(self, a, b):
        if self.is_k(a) and self.is_k(b): return self.k(1, int(self.kval(a) == self.kval(b)))
        return self._add(1, "eq", self.width(a), a, b)
    def ult(self, a, b):
        if self.is_k(a) and self.is_k(b): return self.k(1, int(self.kval(a) < self.kval(b)))
        return self._add(1, "ult", self.width(a), a, b)
    def ule(self, a, b): return self.no(self.ult(b, a))
    def add(self, a, b):
        if self.is_k(a) and self.is_k(b): return self.k(self.width(a), self.kval(a) + self.kval(b))
        return self._add(self.width(a), "add", self.width(a), a, b)
    def sub(self, a, b):
        if self.is_k(a) and self.is_k(b): return self.k(self.width(a), self.kval(a) - self.kval(b))
        return self._add(self.width(a), "sub", self.width(a), a, b)
    def band(self, a, b):
        if self.is_k(a) and self.is_k(b): return self.k(self.width(a), self.kval(a) & self.kval(b))
        return self._add(self.width(a), "band", self.width(a), a, b)
    def bor(self, a, b): return self._add(self.width(a), "bor", self.width(a), a, b)
    def ite(self, c, a, b):
        if self.is_k(c): return a if self.kval(c) else b
        if a == b: return a
        return self._add(self.width(a), "ite", self.width(a), c, a, b)
    def no(self, a): return self.ite(a, self.k(1, 0), self.k(1, 1))
    def both(self, a, b): return self.ite(a, b, self.k(1, 0))
    def either(self, a, b): return self.ite(a, self.k(1, 1), b)

    def sll_var(self, a, sh):
        """Barrel shift left for 32-bit a by 5-bit sh."""
        r = a
        for i in range(5):
            sh_i = self._add(32, "concat", 1 << i, self.sl(r, 31 - (1 << i), 0), self.k(1 << i, 0))
            r = self.ite(self.bit(sh, i), sh_i, r)
        return r

    def srl_const(self, a, k):
        if k == 0: return a
        if self.is_k(a): return self.k(self.width(a), self.kval(a) >> k)
        return self.zext(self.sl(a, self.width(a) - 1, k), self.width(a))

    def sll_const(self, a, k):
        if k == 0: return a
        if self.is_k(a): return self.k(self.width(a), self.kval(a) << k)
        return self._add(self.width(a), "concat", k, self.sl(a, self.width(a) - 1 - k, 0), self.k(k, 0))

    def remu_small(self, a, b, bits=8):
        """Exact unsigned remainder a % b for 8-bit values (b > 0) via restoring division."""
        rem = self.k(bits, 0)
        b_ext = self.zext(b, bits + 1)
        for i in range(bits - 1, -1, -1):
            cand = self._add(bits + 1, "concat", 1, rem, self.bit(a, i))
            ge = self.no(self.ult(cand, b_ext))
            diff = self.sub(cand, b_ext)
            rem = self.sl(self.ite(ge, diff, cand), bits - 1, 0)
        return rem


# ---- Symbolic RV32IMC state-merging executor ----

def sym_exec_csa1(code, S, last_u, hop_inc, chan_map, chan_map_used):
    """Symbolically execute ble_ll_conn_calc_dci(conn, latency=1) straight from the compiled RV32IMC binary!
    Uses path-merging at join points (each symbolic branch explores both paths and merges registers+memory with `ite`).
    """
    regs = [S.k(32, 0)] * 32
    regs[1] = S.k(32, RET_PC)     # ra
    regs[2] = S.k(32, STACK_TOP)  # sp
    regs[10] = S.k(32, CONN_BASE) # a0 = conn
    regs[11] = S.k(32, 1)         # a1 = latency = 1

    # Byte-addressable symbolic memory for conn struct + stack
    mem = {}
    for off in range(4):
        mem[CONN_BASE + off] = S.k(8, 0)  # flags = 0 (csa2 = 0)
    for off in range(5):
        lo = 8 * off
        if lo + 8 <= 37:
            mem[CONN_BASE + 30 + off] = S.sl(chan_map, lo + 7, lo)
        else:
            mem[CONN_BASE + 30 + off] = S.zext(S.sl(chan_map, 36, 32), 8)
    mem[CONN_BASE + 44] = S.zext(hop_inc, 8)
    mem[CONN_BASE + 45] = S.k(8, 0)       # initial data_chan_index
    mem[CONN_BASE + 46] = S.zext(last_u, 8)
    mem[CONN_BASE + 47] = S.zext(chan_map_used, 8)

    def read_byte(m, addr):
        if S.is_k(addr):
            a = S.kval(addr)
            return m.get(a, S.k(8, 0))
        # Symbolic byte address inside chan_map[0..4] (CONN_BASE + 30 .. 34) — or out of range (e.g. curchan=37 -> byte 4!)
        # Support offsets 0..7 from CONN_BASE+30 cleanly (covering curchan up to 63, including 37 -> offset 4, bit 5!)
        r = S.k(8, 0)
        for off in range(8):
            a = CONN_BASE + 30 + off
            r = S.ite(S.eq(addr, S.k(32, a)), m.get(a, S.k(8, 0)), r)
        return r

    def read_word(m, addr):
        assert S.is_k(addr)
        a = S.kval(addr)
        b0, b1, b2, b3 = (m.get(a + i, S.k(8, 0)) for i in range(4))
        return S.concat(S.concat(b3, b2), S.concat(b1, b0))

    def write_byte(m, addr, val):
        assert S.is_k(addr)
        m2 = dict(m); m2[S.kval(addr)] = S.sl(val, 7, 0); return m2

    def write_word(m, addr, val):
        assert S.is_k(addr)
        a = S.kval(addr); m2 = dict(m)
        for i in range(4): m2[a + i] = S.sl(val, 8 * i + 7, 8 * i)
        return m2

    def merge_state(cond, st_t, st_f):
        rt, mt = st_t; rf, mf = st_f
        rm = [S.ite(cond, a, b) for a, b in zip(rt, rf)]
        keys = set(mt) | set(mf)
        mm = {k: S.ite(cond, mt.get(k, S.k(8, 0)), mf.get(k, S.k(8, 0))) for k in keys}
        return rm, mm

    # Step concrete-PC states with join-point merging:
    # A worklist keyed by (pc, concrete_loop_tuple) merges states at the same PC!
    def step_one(pc, regs, mem):
        w, ilen = fetch(code, pc)
        opc = w & 0x7F
        rd = (w >> 7) & 0x1F
        f3 = (w >> 12) & 7
        rs1 = (w >> 15) & 0x1F
        rs2 = (w >> 20) & 0x1F
        f7 = (w >> 25) & 0x7F
        r = list(regs); m = mem; npc = pc + ilen

        def set_r(d, v):
            if d != 0: r[d] = v

        if opc == 0x13:  # OP-IMM
            imm = sext(w >> 20, 12)
            if f3 == 0: set_r(rd, S.add(r[rs1], S.k(32, imm)))
            elif f3 == 7: set_r(rd, S.band(r[rs1], S.k(32, imm)))
            elif f3 == 1: set_r(rd, S.sll_const(r[rs1], rs2))
            elif f3 == 5 and f7 == 0: set_r(rd, S.srl_const(r[rs1], rs2))
            else: raise NotImplementedError(f"OP-IMM f3={f3} f7={f7} at 0x{pc:x}")
            return [(npc, r, m, None)]
        elif opc == 0x33:  # OP / MULDIV
            if f7 == 0 and f3 == 0: set_r(rd, S.add(r[rs1], r[rs2]))
            elif f7 == 0 and f3 == 1: set_r(rd, S.sll_var(r[rs1], S.sl(r[rs2], 4, 0)))
            elif f7 == 0 and f3 == 7: set_r(rd, S.band(r[rs1], r[rs2]))
            elif f7 == 1 and f3 == 7:  # remu
                rem = S.remu_small(S.sl(r[rs1], 7, 0), S.sl(r[rs2], 7, 0), 8)
                set_r(rd, S.zext(rem, 32))
            else: raise NotImplementedError(f"OP f3={f3} f7={f7} at 0x{pc:x}")
            return [(npc, r, m, None)]
        elif opc == 0x03:  # LOAD
            imm = sext(w >> 20, 12)
            addr = S.add(r[rs1], S.k(32, imm))
            if f3 == 2: set_r(rd, read_word(m, addr))
            elif f3 == 4: set_r(rd, S.zext(read_byte(m, addr), 32))
            else: raise NotImplementedError(f"LOAD f3={f3} at 0x{pc:x}")
            return [(npc, r, m, None)]
        elif opc == 0x23:  # STORE
            imm = sext(((w >> 25) << 5) | ((w >> 7) & 0x1F), 12)
            addr = S.add(r[rs1], S.k(32, imm))
            if f3 == 0: m = write_byte(m, addr, r[rs2])
            elif f3 == 2: m = write_word(m, addr, r[rs2])
            else: raise NotImplementedError(f"STORE f3={f3} at 0x{pc:x}")
            return [(npc, r, m, None)]
        elif opc == 0x6F:  # JAL
            imm = sext((((w >> 31) & 1) << 20) | (((w >> 12) & 0xFF) << 12) | (((w >> 20) & 1) << 11) | (((w >> 21) & 0x3FF) << 1), 21)
            set_r(rd, S.k(32, npc))
            return [((pc + imm) & 0xFFFFFFFF, r, m, None)]
        elif opc == 0x67:  # JALR
            imm = sext(w >> 20, 12)
            tgt = S.add(r[rs1], S.k(32, imm))
            assert S.is_k(tgt), f"symbolic jalr at 0x{pc:x}"
            set_r(rd, S.k(32, npc))
            return [(S.kval(tgt) & ~1, r, m, None)]
        elif opc == 0x63:  # BRANCH
            imm = sext((((w >> 31) & 1) << 12) | (((w >> 7) & 1) << 11) | (((w >> 25) & 0x3F) << 5) | (((w >> 8) & 0xF) << 1), 13)
            tgt = (pc + imm) & 0xFFFFFFFF
            if f3 == 0: cond = S.eq(r[rs1], r[rs2])
            elif f3 == 1: cond = S.no(S.eq(r[rs1], r[rs2]))
            elif f3 == 7: cond = S.no(S.ult(r[rs1], r[rs2]))
            else: raise NotImplementedError(f"BRANCH f3={f3} at 0x{pc:x}")
            if S.is_k(cond):
                return [(tgt if S.kval(cond) else npc, r, m, None)]
            return [(tgt, r, m, cond), (npc, r, m, S.no(cond))]
        raise NotImplementedError(f"opc 0x{opc:02x} (0x{w:08x}) at 0x{pc:x}")

    # Topological / lockstep symbolic execution with exact state merging!
    # We keep active paths grouped by (pc, concrete_loop_key) where concrete_loop_key = (a5, a2) when inside remap!
    # Priority order: execute lowest PC (inside remap loop, execute inner loop body before outer exit, and always
    # finish remap before returning to caller).
    def state_key(pc, r):
        # Inside ble_ll_utils_chan_map_remap (0xa6..0x104): keep loop counters a5 (x15) and a2 (x12) concrete if constant!
        if 0xae <= pc <= 0xe0:
            a5 = S.kval(r[15]) if S.is_k(r[15]) else -1
            a2 = S.kval(r[12]) if (0xbe <= pc <= 0xda and S.is_k(r[12])) else -1
            return (pc, a5, a2)
        return (pc, -1, -1)

    def priority(key):
        pc, a5, a2 = key
        # Return address last!
        if pc == RET_PC: return (9, 0, 0, 0)
        # Inside remap loop: advance by (a5, a2, pc) so iterations merge cleanly!
        if 0xa6 <= pc <= 0x102:
            if pc >= 0xe2: return (2, 99, 99, pc)  # exit / assert after loop finishes
            return (2, a5 if a5 >= 0 else -1, a2 if a2 >= 0 else -1, pc)
        if pc >= 0x9e: return (3, 0, 0, pc)        # after jal remap
        return (1, 0, 0, pc)

    states = {}  # key -> (path_cond, regs, mem)
    k0 = state_key(0, regs)
    states[k0] = (S.k(1, 1), regs, mem)
    assert_cond = S.k(1, 0)

    steps = 0
    while True:
        runnable = [k for k in states if k[0] != RET_PC]
        if not runnable:
            break
        key = min(runnable, key=priority)
        pc = key[0]
        pcond, r, m = states.pop(key)
        # Detect hitting BLE_LL_ASSERT(0) at 0xe2
        if pc == 0xe2:
            assert_cond = S.either(assert_cond, pcond)
            continue
        steps += 1
        assert steps < 5000, f"too many symbolic steps at pc=0x{pc:x}"
        for npc, nr, nm, br in step_one(pc, r, m):
            ncond = pcond if br is None else S.both(pcond, br)
            if S.is_k(ncond) and S.kval(ncond) == 0:
                continue
            nk = state_key(npc, nr)
            if nk in states:
                oc, or_, om = states[nk]
                # Merge: if ncond then (nr, nm) else (or_, om)
                mr, mm = merge_state(ncond, (nr, nm), (or_, om))
                states[nk] = (S.either(oc, ncond), mr, mm)
            else:
                states[nk] = (ncond, nr, nm)

    ret_cond, ret_r, ret_m = states[(RET_PC, -1, -1)]
    return ret_r[10], ret_m[CONN_BASE + 46], assert_cond, ret_cond, steps


# ---- Core Spec Vol 6, Part B, §4.5.8.2 circuit ----

def spec_csa1_circuit(S, last_u, hop_inc, chan_map):
    """Exact Bluetooth Core Spec v5.4 Vol 6, Part B, §4.5.8.2 as a word-level circuit."""
    # numUsedChannels = popcount(chan_map[36:0])
    used = S.k(6, 0)
    for i in range(37):
        used = S.add(used, S.zext(S.bit(chan_map, i), 6))

    # unmappedChannel = (lastUnmappedChannel + hopIncrement) mod 37
    s = S.add(S.zext(last_u, 6), S.zext(hop_inc, 6))
    ge37 = S.no(S.ult(s, S.k(6, 37)))
    unmapped = S.ite(ge37, S.sub(s, S.k(6, 37)), s)

    # is unmappedChannel used in chan_map?
    is_used = S.k(1, 0)
    for i in range(37):
        is_used = S.ite(S.eq(unmapped, S.k(6, i)), S.bit(chan_map, i), is_used)

    # remappingIndex = unmappedChannel mod numUsedChannels
    rem_idx = S.remu_small(S.zext(unmapped, 8), S.zext(used, 8), 8)

    # remappingTable[rem_idx]
    cntr = S.k(6, 0)
    remapped = S.k(6, 0)
    for i in range(37):
        bi = S.bit(chan_map, i)
        hit = S.both(bi, S.eq(S.zext(cntr, 8), rem_idx))
        remapped = S.ite(hit, S.k(6, i), remapped)
        cntr = S.ite(bi, S.add(cntr, S.k(6, 1)), cntr)

    data_chan = S.ite(is_used, unmapped, remapped)
    return unmapped, data_chan, used


def concrete_run(code, last_u, hop_inc, chan_map):
    """Concrete step-by-step RV32IMC execution for replaying a counterexample."""
    used = bin(chan_map).count("1")
    regs = [0] * 32
    regs[1] = RET_PC; regs[2] = STACK_TOP; regs[10] = CONN_BASE; regs[11] = 1
    mem = {}
    for off in range(4): mem[CONN_BASE + off] = 0
    for off in range(5): mem[CONN_BASE + 30 + off] = (chan_map >> (8 * off)) & 0xFF
    mem[CONN_BASE + 44] = hop_inc
    mem[CONN_BASE + 45] = 0
    mem[CONN_BASE + 46] = last_u
    mem[CONN_BASE + 47] = used

    pc = 0; steps = 0
    while pc != RET_PC and steps < 500:
        if pc == 0xe2:
            return None, mem[CONN_BASE + 46], steps, True
        w, ilen = fetch(code, pc)
        opc = w & 0x7F; rd = (w >> 7) & 0x1F; f3 = (w >> 12) & 7
        rs1 = (w >> 15) & 0x1F; rs2 = (w >> 20) & 0x1F; f7 = (w >> 25) & 0x7F
        npc = pc + ilen
        if opc == 0x13:
            imm = sext(w >> 20, 12)
            v = ((regs[rs1] + imm) if f3 == 0 else (regs[rs1] & imm) if f3 == 7 else (regs[rs1] << rs2) if f3 == 1 else (regs[rs1] >> rs2)) & 0xFFFFFFFF
            if rd: regs[rd] = v
        elif opc == 0x33:
            if f7 == 0 and f3 == 0: v = (regs[rs1] + regs[rs2]) & 0xFFFFFFFF
            elif f7 == 0 and f3 == 1: v = (regs[rs1] << (regs[rs2] & 31)) & 0xFFFFFFFF
            elif f7 == 0 and f3 == 7: v = regs[rs1] & regs[rs2]
            elif f7 == 1 and f3 == 7: v = regs[rs1] % regs[rs2]
            else: raise NotImplementedError
            if rd: regs[rd] = v
        elif opc == 0x03:
            a = (regs[rs1] + sext(w >> 20, 12)) & 0xFFFFFFFF
            v = sum(mem.get(a + i, 0) << (8 * i) for i in range(4)) if f3 == 2 else mem.get(a, 0)
            if rd: regs[rd] = v
        elif opc == 0x23:
            a = (regs[rs1] + sext(((w >> 25) << 5) | ((w >> 7) & 0x1F), 12)) & 0xFFFFFFFF
            if f3 == 0: mem[a] = regs[rs2] & 0xFF
            else:
                for i in range(4): mem[a + i] = (regs[rs2] >> (8 * i)) & 0xFF
        elif opc == 0x6F:
            imm = sext((((w >> 31) & 1) << 20) | (((w >> 12) & 0xFF) << 12) | (((w >> 20) & 1) << 11) | (((w >> 21) & 0x3FF) << 1), 21)
            if rd: regs[rd] = npc
            npc = (pc + imm) & 0xFFFFFFFF
        elif opc == 0x67:
            t = (regs[rs1] + sext(w >> 20, 12)) & ~1
            if rd: regs[rd] = npc
            npc = t
        elif opc == 0x63:
            imm = sext((((w >> 31) & 1) << 12) | (((w >> 7) & 1) << 11) | (((w >> 25) & 0x3F) << 5) | (((w >> 8) & 0xF) << 1), 13)
            take = (regs[rs1] == regs[rs2]) if f3 == 0 else (regs[rs1] != regs[rs2]) if f3 == 1 else (regs[rs1] >= regs[rs2])
            if take: npc = (pc + imm) & 0xFFFFFFFF
        pc = npc; steps += 1
    return regs[10], mem[CONN_BASE + 46], steps, False


def spec_py(last_u, hop_inc, chan_map):
    u = (last_u + hop_inc) % 37
    if (chan_map >> u) & 1:
        return u, u
    used = [c for c in range(37) if (chan_map >> c) & 1]
    return u, used[u % len(used)]


def check_binary(bin_path, mode="both"):
    code = Path(bin_path).read_bytes()
    S = Sym()
    last_u = S.inp(6)
    hop_inc = S.inp(5)
    chan_map = S.inp(37)

    spec_u, spec_ch, used = spec_csa1_circuit(S, last_u, hop_inc, chan_map)
    rv_a0, rv_last, hit_assert, ret_cond, nsteps = sym_exec_csa1(code, S, last_u, hop_inc, chan_map, used)

    # Core Spec Vol 6, Part B, §4.5.8.2 preconditions:
    pre = S.both(S.ult(last_u, S.k(6, 37)),
          S.both(S.ule(S.k(5, 5), hop_inc),
          S.both(S.ule(hop_inc, S.k(5, 16)),
                 S.ule(S.k(6, 2), used))))

    ok_ch = S.eq(rv_a0, S.zext(spec_ch, 32))
    ok_u = S.eq(rv_last, S.zext(spec_u, 8))
    ok_no_assert = S.no(hit_assert)

    if mode == "channel":
        prop = S.both(ok_no_assert, ok_ch)
    elif mode == "unmapped":
        prop = S.both(ok_no_assert, ok_u)
    else:
        prop = S.both(ok_no_assert, S.both(ok_ch, ok_u))

    b = Blast(S.c.nodes)
    cl = b.goal([pre], prop)
    d = tempfile.mkdtemp()
    cnf = os.path.join(d, "q.cnf")
    with open(cnf, "w") as f:
        f.write(f"p cnf {b.nv - 1} {len(cl)}\n")
        f.writelines(" ".join(map(str, c)) + " 0\n" for c in cl)
    t0 = time.time()
    r = subprocess.run([CADICAL, cnf], capture_output=True, text=True)
    dt = time.time() - t0
    os.system(f"rm -rf {d}")

    if "s UNSATISFIABLE" in r.stdout:
        print(f"PROVED (UNSAT) [{mode}] {bin_path}: {len(S.c.nodes)} circuit nodes, {b.nv-1} SAT vars, {len(cl)} clauses, {dt:.3f}s ({nsteps} sym steps)")
        return True

    # Extract concrete counterexample from CaDiCaL's model!
    vals = {}
    for line in r.stdout.splitlines():
        if line.startswith("v "):
            for tok in line.split()[1:]:
                v = int(tok)
                if v != 0:
                    vals[abs(v)] = 1 if v > 0 else 0
    def read_node(nid):
        return sum((vals.get(lit, 0) if lit > 0 else 1 - vals.get(-lit, 0)) << i for i, lit in enumerate(b.L[nid]))

    cex_last = read_node(last_u)
    cex_hop = read_node(hop_inc)
    cex_cm = read_node(chan_map)
    su, sch = spec_py(cex_last, cex_hop, cex_cm)
    ra0, rlast, csteps, asserted = concrete_run(code, cex_last, cex_hop, cex_cm)
    used_list = [c for c in range(37) if (cex_cm >> c) & 1]
    print(f"COUNTEREXAMPLE FOUND (SAT) [{mode}] {bin_path} in {dt:.3f}s!")
    print(f"  input:     last_unmapped={cex_last}, hop_inc={cex_hop} (sum={cex_last + cex_hop}), num_used={len(used_list)}, chan_map=0x{cex_cm:010x}")
    print(f"  used ch:   {used_list}")
    print(f"  Core Spec: unmapped={su}, data_channel={sch}")
    print(f"  RV32IMC:   unmapped={rlast}, data_channel={ra0} (asserted={asserted}, {csteps} RV32IMC instructions)")
    return False


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("bin")
    ap.add_argument("--mode", choices=("both", "channel", "unmapped"), default="both")
    a = ap.parse_args()
    sys.exit(0 if check_binary(a.bin, a.mode) else 1)
