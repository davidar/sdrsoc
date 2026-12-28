# SPDX-License-Identifier: MIT
"""The observer: the invariants of the core and one clock's facts, each a small circuit of its own (prove.py; src/Cut.antt). Untrusted.

A state clause is about the registers: its inputs are register numbers, and one text gives the clause before and after a clock. A fact is
about one clock: its inputs are nodes of the netlist (registers before and after, inputs, internal wires).
"""
from cnet import ARGS, Shared
ARGS1 = {op: tuple(j + 1 for j in a) for op, a in ARGS.items()}         # positions of the node arguments in (op, ...)
E = "execute_INSTRUCTION"      # the instruction word in execute
EV, EPC, ERVC = "execute_arbitration_isValid", "decode_to_execute_PC", "decode_to_execute_IS_RVC"
DV, DI, DPC, DRVC = "IBusSimplePlugin_injector_decodeInput_valid", "IBusSimplePlugin_injector_decodeInput_payload_rsp_inst", \
    "IBusSimplePlugin_decodePc_pcReg", "IBusSimplePlugin_injector_decodeInput_payload_isRvc"
CTRL = """decode_to_execute_SRC_LESS_UNSIGNED decode_to_execute_SRC_USE_SUB_LESS decode_to_execute_SRC2_FORCE_ZERO _zz_execute_BRANCH_CTRL
 _zz_execute_SRC1_CTRL _zz_execute_SRC2_CTRL decode_to_execute_RS1_USE decode_to_execute_RS2_USE decode_to_execute_MEMORY_ENABLE
 _zz_execute_ENV_CTRL dBus_cmd_payload_wr _zz_execute_SHIFT_CTRL decode_to_execute_IS_CSR decode_to_execute_IS_MUL decode_to_execute_IS_DIV
 _zz_execute_ALU_CTRL _zz_execute_ALU_BITWISE_CTRL _zz_lastStageRegFileWrite_valid decode_to_execute_CSR_WRITE_OPCODE
 decode_to_execute_IS_RS1_SIGNED decode_to_execute_IS_RS2_SIGNED execute_CsrPlugin_csr_768 execute_CsrPlugin_csr_772 execute_CsrPlugin_csr_773
 execute_CsrPlugin_csr_833 execute_CsrPlugin_csr_834 execute_CsrPlugin_csr_836 execute_CsrPlugin_csr_832 execute_CsrPlugin_csr_769
 execute_CsrPlugin_csr_2816 execute_CsrPlugin_csr_2818 execute_CsrPlugin_csr_2944 execute_CsrPlugin_csr_2946
 execute_CsrPlugin_csr_784 execute_CsrPlugin_csr_835 execute_CsrPlugin_csr_3857 execute_CsrPlugin_csr_3858 execute_CsrPlugin_csr_3859
 execute_CsrPlugin_csr_3860 execute_CsrPlugin_csr_3861 decode_to_execute_CSR_READ_OPCODE""".split()
ACT, AMP, SHR = "execute_LightShifterPlugin_isActive", "execute_LightShifterPlugin_amplitudeReg", "execute_LightShifterPlugin_shiftReg"
HB, HA = "HazardSimplePlugin_writeBackBuffer_valid", "HazardSimplePlugin_writeBackBuffer_payload_address"
P0, P1 = "_zz_RegFilePlugin_regFile_port0", "_zz_RegFilePlugin_regFile_port1"
TRAP, LIB = "CsrPlugin_hadException", "CsrPlugin_pipelineLiberator_pcValids_0"
EXD, EXE = "CsrPlugin_exceptionPendings_0", "CsrPlugin_exceptionPendings_1"
SENT, CYC, WE = "_zz_dBus_cmd_valid", "dcyc", "dwe"                      # the load in execute has asked; the bus register holds a request; it is a write
BA, BZ, BD_ = "dBus_cmd_halfPipe_payload_address", "dBus_cmd_halfPipe_payload_size", "ddatw"
CODE = "CsrPlugin_exceptionPortCtrl_exceptionContext_code"
MA, MB, ACC, OK, MC, DC, DD, DR = ["execute_MulDivIterativePlugin_" + x for x in ("rs1", "rs2", "accumulator", "frontendOk", "mul_counter_value", "div_counter_value", "div_done", "div_result")]
REV = "_zz_execute_MulDivIterativePlugin_div_result_5"


S1V, S1PC, INC = "IBusSimplePlugin_iBusRsp_stages_1_input_valid", "IBusSimplePlugin_decompressor_input_payload_pc", "IBusSimplePlugin_fetchPc_inc"
PEND, DISC, OCC = "IBusSimplePlugin_pending_value", "IBusSimplePlugin_rspJoin_rspBuffer_discardCounter", "io_occupancy"
BV, BD, T2 = "IBusSimplePlugin_decompressor_bufferValid", "IBusSimplePlugin_decompressor_bufferData", "IBusSimplePlugin_decompressor_throw2BytesReg"


# constants the proof is about, whatever they are: an address of the code memory, the word there (two halves), and the halves decompressed
GHOSTS = ("memA", 30), ("memL", 16), ("memU", 16), ("memXL", 32), ("memXU", 32)


class Obs:
    """nodes of a circuit of its own. state: input k is register k; else input k is node k of the netlist"""
    def __init__(self, core, state): self.k, self.c, self.state, self.names = core, Shared(), state, {}
    def leaf(self, n): return self.c.add(self.k.c.width[n], "input", self.k.c.width[n], n)
    def w(self, n): return self.c.width[n]
    def reg(self, n):
        i = self.k.R[n]; return self.c.add(self.k.c.width[i], *self.k.c.nodes[i]) if self.state else self.leaf(i)
    def next(self, n): assert not self.state; return self.leaf(self.k.N[n])
    def inp(self, n): assert not self.state; return self.leaf(self.k.I[n])
    def out(self, n): assert not self.state; return self.leaf(self.k.O[n])
    def const(self, w, v): return self.c.const(w, v)
    def redo(self, n, sub):
        """the netlist's node n again, over other leaves: sub maps netlist nodes to nodes of this circuit"""
        memo = {}
        def go(i):
            if i in sub: return sub[i]
            if i not in memo:
                nd = self.k.c.nodes[i]; assert nd[0] != "input", ("a leaf of the netlist", nd)
                memo[i] = self.c.add(self.k.c.width[i], nd[0], *(go(x) if j + 1 in ARGS1[nd[0]] else x for j, x in enumerate(nd[1:])))
            return memo[i]
        return go(n)
    def circuit(self, top):
        """the nodes that `top` needs, renumbered; top is the last"""
        seen = set(); todo = [top]
        while todo:
            i = todo.pop()
            if i not in seen: seen.add(i); nd = self.c.nodes[i]; todo += [nd[j] for j in ARGS1[nd[0]]]
        o = sorted(seen); new = {i: j for j, i in enumerate(o)}
        return [(nd[0], *(new[x] if j + 1 in ARGS1[nd[0]] else x for j, x in enumerate(nd[1:]))) for nd in (self.c.nodes[i] for i in o)]
    def nick(self, n, text, unf=""): self.names[n] = (text, unf); return n     # what Say.antt calls this node: of the same value by computing
    def _s(self, a, b): assert self.w(a) == self.w(b), (self.w(a), self.w(b)); return self.w(a)
    def eq(self, a, b): return self.c.add(1, "eq", self._s(a, b), a, b)
    def ult(self, a, b): return self.c.add(1, "ult", self._s(a, b), a, b)
    def add(self, a, b): w = self._s(a, b); return self.c.add(w, "add", w, a, b)
    def sub(self, a, b): w = self._s(a, b); return self.c.add(w, "sub", w, a, b)
    def band(self, a, b): w = self._s(a, b); return self.c.add(w, "band", w, a, b)
    def bor(self, a, b): w = self._s(a, b); return self.c.add(w, "bor", w, a, b)
    def bxor(self, a, b): w = self._s(a, b); return self.c.add(w, "bxor", w, a, b)
    def bnot(self, a): w = self.w(a); return self.c.add(w, "bnot", w, a)
    def slice(self, a, u, l): return self.c.add(u + 1 - l, "slice", a, u, l)
    def bit(self, a, i): return self.slice(a, i, i)
    def cat(self, hi, *lo):
        for x in lo: hi = self.c.add(self.w(hi) + self.w(x), "concat", self.w(x), hi, x)
        return hi
    def ext(self, a, w): return a if self.w(a) == w else self.cat(self.const(w - self.w(a), 0), a)
    def ite(self, c, a, b): assert self.w(c) == 1; w = self._s(a, b); return self.c.add(w, "ite", w, c, a, b)
    def is_(self, a, v): return self.eq(a, self.const(self.w(a), v))
    def both(self, *cs):
        r = cs[-1]
        for x in reversed(cs[:-1]): r = self.ite(x, r, self.const(1, 0))
        return r
    def either(self, *cs):
        r = cs[-1]
        for x in reversed(cs[:-1]): r = self.ite(x, self.const(1, 1), r)
        return r
    def no(self, c): return self.ite(c, self.const(1, 0), self.const(1, 1))
    def imp(self, a, b): return self.ite(a, b, self.const(1, 1))
    def cases(self, *arms):
        r = arms[-1]
        for i in range(len(arms) - 3, -1, -2): r = self.ite(arms[i], arms[i + 1], r)
        return r
    # the register file read at a 5-bit address: the contract's function, one comparison after the other
    def rf(self, r, a):
        x = self.const(32, 0)
        for i in range(31, -1, -1): x = self.ite(self.is_(a, i), r(f"rf{i}"), x)
        return x


def decoded(o, name):
    """what decode puts into the control register `name`, as a node over the instruction word in decode"""
    n = o.k.N[name]; nd = o.k.c.nodes[n]; me = o.k.R[name]
    assert nd[0] == "ite" and me in nd[3:5], (name, nd)
    return nd[4] if nd[3] == me else nd[3]


def imm_i(o, w): return o.cat(o.ite(o.bit(w, 31), o.const(20, -1), o.const(20, 0)), o.slice(w, 31, 20))


def alu_class(o, w):
    """register-register (0x33 without the M extension) and register-immediate (0x13), as the ISA encodes them"""
    f3, f7, op = o.slice(w, 14, 12), o.slice(w, 31, 25), o.slice(w, 6, 0)
    sh = o.either(o.is_(f3, 1), o.is_(f3, 5))
    rr = o.both(o.is_(op, 0x33), o.either(o.is_(f7, 0), o.both(o.is_(f7, 0x20), o.either(o.is_(f3, 0), o.is_(f3, 5)))))
    ri = o.both(o.is_(op, 0x13), o.either(o.no(sh), o.is_(f7, 0), o.both(o.is_(f7, 0x20), o.is_(f3, 5))))
    return o.either(rr, ri)


def op(o, w, k): return o.is_(o.slice(w, 6, 0), k)
def is_jalr(o, w): return o.both(op(o, w, 0x67), o.is_(o.slice(w, 14, 12), 0))
def is_branch(o, w): f3 = o.slice(w, 14, 12); return o.both(op(o, w, 0x63), o.no(o.either(o.is_(f3, 2), o.is_(f3, 3))))
def onward(o, w):
    """arithmetic, lui, auipc: the program goes on behind them"""
    return o.either(alu_class(o, w), op(o, w, 0x37), op(o, w, 0x17))
def plain(o, w):
    """... and the jumps and branches: all that has to do with nothing but the registers and the pc"""
    return o.either(onward(o, w), op(o, w, 0x6f), is_jalr(o, w), is_branch(o, w))


# The rest as the model writes it, `or` and `and` nested the same way (Classes.antt compares them)
def ors(o, *a):
    r = a[0]
    for x in a[1:]: r = o.either(r, x)
    return r
def ands(o, *a):
    r = a[0]
    for x in a[1:]: r = o.both(r, x)
    return r
def elem(o, a, *ks):
    r = o.const(1, 0)
    for k in reversed(ks): r = o.either(o.is_(a, k), r)
    return r
MRET, WFI = 0x30200073, 0x10500073
def is_mret(o, w): return o.is_(w, MRET)
def is_idle(o, w): return o.either(o.is_(w, WFI), o.both(op(o, w, 15), o.ult(o.slice(w, 14, 12), o.const(3, 2))))
def reads_0(o, w):
    k = o.slice(w, 31, 20); up = o.ult(o.const(5, 2), o.slice(k, 4, 0)); page = o.slice(k, 11, 5)
    return ors(o, o.is_(o.slice(k, 11, 2), 232), o.is_(o.slice(k, 11, 4), 59), elem(o, k, 784, 835, 2816, 2818, 2944, 2946), o.both(up, elem(o, page, 25, 88, 92)),
               ands(o, o.no(o.is_(o.slice(w, 13, 12), 1)), o.is_(o.slice(w, 19, 15), 0), o.either(o.both(up, elem(o, page, 96, 100)), elem(o, k, 3857, 3858, 3859, 3860, 3861))))
def counter(o, w): return ands(o, op(o, w, 0x73), o.no(o.is_(o.slice(w, 13, 12), 0)), elem(o, o.slice(w, 31, 20), 2816, 2818, 2944, 2946))
def is_csr(o, w):
    return ands(o, op(o, w, 0x73), o.no(o.is_(o.slice(w, 13, 12), 0)), o.either(elem(o, o.slice(w, 31, 20), 768, 769, 772, 773, 832, 833, 834, 836), reads_0(o, w)))
ECALL, EBREAK = 0x73, 0x00100073
def is_mul(o, w): return o.both(op(o, w, 51), o.is_(o.slice(w, 31, 25), 1))
def mulw(o, w): return o.both(is_mul(o, w), o.no(o.bit(o.slice(w, 14, 12), 2)))
def divw(o, w): return o.both(is_mul(o, w), o.bit(o.slice(w, 14, 12), 2))
def is_load(o, w): return o.both(op(o, w, 3), elem(o, o.slice(w, 14, 12), 0, 1, 2, 4, 5))
def is_store(o, w): return o.both(op(o, w, 35), o.ult(o.slice(w, 14, 12), o.const(3, 3)))
def legal(o, w):
    return ors(o, alu_class(o, w), is_mul(o, w), is_branch(o, w), is_load(o, w), is_store(o, w), is_jalr(o, w), o.both(op(o, w, 15), o.ult(o.slice(w, 14, 12), o.const(3, 2))), is_csr(o, w),
               elem(o, o.slice(w, 6, 0), 55, 23, 111), o.is_(w, MRET), o.is_(w, WFI))
def why(o, w):
    """the cause of a trap on an illegal word"""
    return o.cases(o.is_(w, ECALL), o.const(4, 11), o.is_(w, EBREAK), o.const(4, 3), o.const(4, 2))
def imm_s(o, w): return o.cat(o.ite(o.bit(w, 31), o.const(20, -1), o.const(20, 0)), o.slice(w, 31, 25), o.slice(w, 11, 7))
def covered(o, w):
    """all that the theorem speaks of so far"""
    return o.either(plain(o, w), is_mret(o, w), is_idle(o, w), is_csr(o, w))


def is_shift(o, w): f3 = o.slice(w, 14, 12); return o.both(alu_class(o, w), o.either(o.is_(f3, 1), o.is_(f3, 5)))
def shift1(o, w, x):
    """x shifted by one place, as the instruction w shifts"""
    return o.ite(o.is_(o.slice(w, 14, 12), 1), o.cat(o.slice(x, 30, 0), o.const(1, 0)),
                 o.cat(o.ite(o.bit(w, 30), o.bit(x, 31), o.const(1, 0)), o.slice(x, 31, 1)))


def clauses(o):
    """name -> (function of a register reader -> node). They hold on every clock after the first with reset up."""
    C = {}
    def st(f): C[f.__name__] = f
    for n in CTRL:
        d = decoded(o, n)
        def f(r, n=n, d=d): return o.imp(r(EV), o.eq(r(n), o.redo(d, {o.k.R[DI]: r(E)})))
        C["ctl_" + n.split("_execute_")[-1].replace("Plugin_", "_")] = f
    legal = o.k.O.get("decode_LEGAL_INSTRUCTION")
    @st
    def legal_e(r): return o.imp(r(EV), o.redo(legal, {o.k.R[DI]: r(E)}))
    @st
    def x0(r): return o.either(r("_zz_5"), o.is_(r("rf0"), 0))
    @st
    def boot(r): return o.imp(r("_zz_5"), o.no(o.either(r(EV), r(DV))))
    def port(p, lo):
        def f(r):
            a = o.slice(r(E), lo + 4, lo)
            return o.imp(r(EV), o.either(o.both(r(HB), o.eq(r(HA), a)), o.eq(r(p), o.rf(r, a))))
        return f
    C["port1"], C["port2"] = port(P0, 15), port(P1, 20)
    @st
    def shift_on(r): return o.imp(r(ACT), o.both(r(EV), o.no(r(HB)), is_shift(o, r(E)), o.no(o.is_(r(AMP), 0)), o.no(o.is_(o.slice(operand(o, r), 4, 0), 0))))
    # where the machine is: the PC of the oldest instruction not yet retired
    @st
    def pc_next(r): return o.imp(r(EV), o.eq(r(DPC), o.add(r(EPC), length(o, r(ERVC)))))
    @st
    def trap_empty(r): return o.imp(o.either(r(TRAP), r(EXE), r(LIB)), o.no(r(EV)))
    @st
    def trap_flushed(r): return o.imp(o.either(r(TRAP), r(EXE), r(EXD)), o.no(o.either(r(DV), r("IBusSimplePlugin_iBusRsp_stages_1_input_valid"))))
    @st
    def trap_one(r): return o.imp(r(TRAP), o.no(o.either(r(EXE), r(EXD))))
    @st
    def exe_one(r): return o.imp(r(EXE), o.no(r(EXD)))
    @st
    def lib_waits(r): return o.imp(r(LIB), r(DV))
    @st
    def exe_pc(r): return o.imp(o.either(r(EXE), r(LIB)), o.eq(r(EPC), r(DPC)))
    @st
    def mpp(r): return o.is_(r("CsrPlugin_mstatus_MPP"), 3)                      # no mode but M
    # the data bus: a load that has asked waits in execute, and the bus register holds its request until the answer
    @st
    def sent(r): return o.imp(r(SENT), o.both(r(EV), o.no(r(HB)), is_load(o, r(E)), r(CYC), o.no(r(WE))))
    @st
    def sent_addr(r): return o.imp(r(SENT), o.eq(r(BA), o.add(r(P0), imm_i(o, r(E)))))
    @st
    def sent_even(r): f2, a = o.slice(r(E), 13, 12), r(BA); return o.imp(r(SENT), o.no(o.cases(o.is_(f2, 1), o.bit(a, 0), o.is_(f2, 2), o.no(o.is_(o.slice(a, 1, 0), 0)), o.const(1, 0))))
    @st
    def sent_quiet(r): return o.imp(o.either(r(EXE), r(TRAP)), o.no(r(SENT)))
    # multiply and divide: the operands are taken on one clock (OK goes up), then one place a clock; mul is done at 32, div at 33
    @st
    def md_on(r): return o.imp(r(OK), o.both(r(EV), is_mul(o, r(E)), o.no(r(HB))))
    @st
    def md_mc(r): return o.either(o.is_(r(MC), 0), o.both(r(OK), mulw(o, r(E)), o.ult(r(MC), o.const(6, 33))))
    @st
    def md_dc(r): return o.ite(o.both(r(OK), divw(o, r(E))), o.ult(r(DC), o.const(6, 34)), o.either(o.is_(r(DC), 0), o.both(o.no(r(OK)), o.is_(r(DC), 33))))
    @st
    def md_dd(r): return o.either(r("_zz_5"), o.eq(r(DD), o.both(r(OK), o.is_(r(DC), 33))))
    @st
    def md_quiet(r): return o.imp(o.either(r(EXE), r(TRAP), r(LIB)), o.no(r(OK)))
    fetch_clauses(o, st)
    return C


def constraint(o):
    """the bus: a read of word memA answers memU, memL (any one address; the memory does not change)"""
    return o.imp(o.both(o.out("icyc"), o.inp("iack"), o.eq(o.out("iadr"), o.reg("memA"))), o.eq(o.inp("idat"), o.cat(o.reg("memU"), o.reg("memL"))))


def start(o):
    """after a clock with reset up: nothing under way, interrupts off, the program at the reset address"""
    n = o.next; q = "CsrPlugin_"; off = (EV, DV, TRAP, EXD, EXE, ACT, SENT, CYC, q + "mstatus_MIE", q + "mie_MSIE", q + "mie_MTIE", q + "mie_MEIE", OK)
    return o.both(*(o.no(n(x)) for x in off), o.eq(n(DPC), o.inp("resetvec")))


def expand(o, h):
    """Rv32.expand, the same choices in the same order: the 32-bit instruction a compressed one stands for, or 0"""
    f = lambda lo, n: o.slice(h, lo + n - 1, lo); c = o.const; z = lambda *x: o.cat(*x); is0 = lambda x: o.is_(x, 0)
    r7, r2, p7, p2, s = f(7, 5), f(2, 5), z(c(2, 1), f(7, 3)), z(c(2, 1), f(2, 3)), f(12, 1); sg = lambda n: o.ite(s, c(n, -1), c(n, 0)); no = c(32, 0)
    I = lambda imm, r1, f3, d, op: z(*imm, r1, c(3, f3) if isinstance(f3, int) else f3, d, c(7, op))
    i6 = (sg(7), r2)
    lw = (c(5, 0), f(5, 1), f(10, 3), f(6, 1), c(2, 0)); s_lw = (c(5, 0), f(5, 1), f(12, 1)), (f(10, 2), f(6, 1), c(2, 0))
    J = lambda d: z(s, f(8, 1), f(9, 2), f(6, 1), f(7, 1), f(2, 1), f(11, 1), f(3, 3), s, sg(8), d, c(7, 111))
    B = lambda f3: z(s, sg(3), f(5, 2), f(2, 1), c(5, 0), p7, c(3, f3), f(10, 2), f(3, 2), s, c(7, 99))
    S = lambda hi, r_2, r_1, lo: z(*hi, r_2, r_1, c(3, 2), *lo, c(7, 35))
    k = z(f(0, 2), f(13, 3)); is_ = lambda n: o.is_(k, n); f10, f5 = f(10, 2), f(5, 2)
    return o.cases(
        is_(0), o.ite(is0(f(5, 8)), no, I((c(2, 0), f(7, 4), f(11, 2), f(5, 1), f(6, 1), c(2, 0)), c(5, 2), 0, p2, 19)),
        is_(2), I(lw, p7, 2, p2, 3), is_(6), S(s_lw[0], p2, p7, s_lw[1]), is_(8), I(i6, r7, 0, r7, 19), is_(9), J(c(5, 1)), is_(10), I(i6, c(5, 0), 0, r7, 19),
        is_(11), o.ite(o.both(is0(s), is0(r2)), no, o.ite(o.is_(r7, 2), I((sg(3), f(3, 2), f(5, 1), f(2, 1), f(6, 1), c(4, 0)), c(5, 2), 0, c(5, 2), 19), z(sg(15), r2, r7, c(7, 55)))),
        is_(12), o.ite(is0(f10), o.ite(is0(s), I((c(7, 0), r2), p7, 5, p7, 19), no), o.ite(o.is_(f10, 1), o.ite(is0(s), I((c(7, 32), r2), p7, 5, p7, 19), no),
                 o.ite(o.is_(f10, 2), I(i6, p7, 7, p7, 19), o.ite(is0(s), z(o.ite(is0(f5), c(7, 32), c(7, 0)), p2, p7,
                 o.ite(is0(f5), c(3, 0), o.ite(o.is_(f5, 1), c(3, 4), o.ite(o.is_(f5, 2), c(3, 6), c(3, 7)))), p7, c(7, 51)), no)))),
        is_(13), J(c(5, 0)), is_(14), B(0), is_(15), B(1), is_(16), o.ite(is0(s), I((c(7, 0), r2), r7, 1, r7, 19), no),
        is_(18), o.ite(is0(r7), no, I((c(4, 0), f(2, 2), s, f(4, 3), c(2, 0)), c(5, 2), 2, r7, 3)),
        is_(20), o.ite(is0(r2), o.ite(is0(r7), o.ite(is0(s), no, c(32, 1048691)), I((c(12, 0),), r7, 0, z(c(4, 0), s), 103)),
                       z(c(7, 0), r2, o.ite(is0(s), c(5, 0), r7), c(3, 0), r7, c(7, 51))),
        is_(22), S((c(4, 0), f(7, 2), s), r2, c(5, 2), (f(9, 3), c(2, 0))), no)


def reserved(o, h):
    f = lambda lo, n: o.slice(h, lo + n - 1, lo); k = o.cat(f(0, 2), f(13, 3)); s = f(12, 1); is_ = o.is_
    return ors(o, ands(o, is_(k, 0), is_(f(5, 8), 0), o.no(is_(h, 0))), ands(o, is_(k, 11), is_(s, 0), is_(f(2, 5), 0)), ands(o, is_(k, 12), is_(s, 1), o.no(is_(f(10, 2), 2))),
               o.both(is_(k, 16), is_(s, 1)), o.both(is_(k, 18), is_(f(7, 5), 0)), is_(h, 32770))


def fetch_clauses(o, st):
    A, ML, MU, XL, XU = (o.reg(n) for n, _ in GHOSTS); M = o.cat(MU, ML)
    @st
    def exp_l(r): return o.eq(XL, expand(o, ML))
    @st
    def exp_u(r): return o.eq(XU, expand(o, MU))
    b3 = lambda x: o.ext(x, 3)
    word = lambda pc: o.slice(pc, 31, 2)
    half = lambda pc: o.ite(o.bit(pc, 1), MU, ML)
    quiet = lambda r: o.no(o.either(r(EXD), r(EXE), r(TRAP)))
    fpc = lambda r: o.ite(r(DV), o.add(r(DPC), length(o, r(DRVC))), r(DPC))           # the next instruction to leave the decompressor
    def at(r):                                                                       # the word fetch works on, or will ask for next
        p = r(S1PC); q = o.add(p, o.const(32, 4))
        return o.ite(o.both(o.no(r(S1V)), r(INC)), o.cat(o.slice(q, 31, 2), o.const(1, 0), o.bit(q, 0)), p)
    @st
    def f_count(r): return o.both(o.eq(r(PEND), o.add(b3(r(OCC)), b3(r("icyc")))), o.eq(r(PEND), o.add(r(DISC), b3(r(S1V)))))
    @st
    def f_disc(r): return o.no(o.ult(r(PEND), r(DISC)))
    @st
    def f_inc(r): return o.imp(r(S1V), r(INC))
    @st
    def f_booted(r): return o.either(r("IBusSimplePlugin_fetchPc_booted"), o.no(o.either(r(EV), r(DV), r(S1V), r(EXD), r(EXE), r(TRAP), r(LIB), r(INC))))
    @st
    def f_buffer(r): return o.imp(r(BV), o.is_(o.slice(r(BD), 1, 0), 3))
    @st
    def f_asked(r): return o.imp(o.both(r(S1V), r("icyc")), o.eq(o.slice(r("iBus_cmd_m2sPipe_payload_pc"), 31, 2), word(r(S1PC))))
    @st
    def f_answer(r): return o.imp(o.both(r(S1V), o.no(r("icyc")), o.eq(word(r(S1PC)), A)), o.eq(r("io_push_rData_inst"), M))
    @st
    def f_where(r):
        w = at(r); hi = lambda x: o.slice(x, 31, 1)
        return o.imp(quiet(r), o.eq(hi(fpc(r)), o.ite(r(BV), o.sub(hi(w), o.const(31, 1)), o.ite(r(T2), o.cat(o.slice(w, 31, 2), o.const(1, 1)), hi(w)))))
    @st
    def f_half(r): return o.imp(o.both(quiet(r), r(BV)), o.both(o.bit(fpc(r), 1), o.no(o.bit(at(r), 1)), o.imp(o.eq(word(fpc(r)), A), o.eq(r(BD), MU))))
    is_x = lambda w, x, h: o.either(reserved(o, h), o.eq(w, x))
    def held(v, pc, w, c):                                                           # v: the stage holds an instruction
        def lo(r):
            h = half(r(pc))
            return o.imp(o.both(v(r), o.eq(word(r(pc)), A)), o.both(o.eq(r(c), o.no(o.is_(o.slice(h, 1, 0), 3))),
                         o.ite(r(c), o.ite(o.bit(r(pc), 1), is_x(r(w), XU, MU), is_x(r(w), XL, ML)), o.eq(o.slice(r(w), 15, 0), h))))
        def hi(r):
            n = o.add(r(pc), o.const(32, 2))
            return o.imp(o.both(v(r), o.no(r(c)), o.eq(word(n), A)), o.eq(o.slice(r(w), 31, 16), half(n)))
        return lo, hi
    for n, x in (("d", (lambda r: r(DV), DPC, DI, DRVC)), ("e", (lambda r: r(EV), EPC, E, ERVC))):
        lo, hi = held(*x); lo.__name__, hi.__name__ = n + "_lo", n + "_hi"; st(lo); st(hi)


def length(o, rvc): return o.ite(rvc, o.const(32, 2), o.const(32, 4))
def operand(o, r):
    """the second operand of an ALU instruction: rs2's value, or the immediate"""
    w = r(E); return o.ite(o.bit(w, 5), o.rf(r, o.slice(w, 24, 20)), imm_i(o, w))
def pc_of(o, r): return o.ite(o.either(r(EV), r(TRAP)), r(EPC), r(DPC))

CSRS = ["CsrPlugin_" + n for n in "mstatus_MIE mstatus_MPIE mie_MSIE mie_MTIE mie_MEIE mtvec_base mepc_base mcause_interrupt mcause_exceptionCode mscratch".split()]
SAYS = "acked, asking, began, counts, muls, mulw, divw, port2, minus-a, minus-b, turned, on-it, on-it', mul-at, mul-at', div-at, div-at', ra, ra', rb, rb', acc, acc', rev, rev', quo, quo', ld-word, sent, sent', addr, code, code', crooked, lawful, loads, port, stores, base, cover, csr-new, csr-old, csr-puts, csrs, idle, mret, branch, busy, busy', cls, dinst, dpc, dv, epc, ev, even-next, even-now, exc, fire, inst, intr, jalr, now-left, now-part, pc, pc', rf, silent, s1, s2, shifts, short, trapped"    # of Alu.antt
UNSAID = ()


def facts(o):
    """one clock, for any program. fire: an instruction retires on this clock"""
    F = {}; r, n = o.reg, o.next; w = r(E); rd = o.slice(w, 11, 7)
    fire, intr = o.out("execute_arbitration_isFiring"), o.out("CsrPlugin_interruptJump"); trap = o.either(r(TRAP), intr)
    cls, sh, f3 = alu_class(o, w), is_shift(o, w), o.slice(w, 14, 12); any_, base, br, jalr, jal = covered(o, w), plain(o, w), is_branch(o, w), is_jalr(o, w), op(o, w, 0x6f); s1, s2 = o.out("execute_SRC1"), o.out("execute_SRC2"); amt = o.slice(s2, 4, 0)
    mret, idle, csr = is_mret(o, w), is_idle(o, w), is_csr(o, w); left, word = o.ite(r(ACT), r(AMP), amt), o.ite(r(ACT), r(SHR), s1); sh1 = shift1(o, w, word)
    writes = o.both(fire, r("_zz_lastStageRegFileWrite_valid")); data = o.out("lastStageRegFileWrite_payload_data"); pc, pc2 = pc_of(o, r), pc_of(o, n)
    F["fire_valid"] = o.imp(fire, r(EV))
    F["fire_no_trap"] = o.imp(fire, o.no(trap))
    for x, y in ((r(E), "inst E"), (fire, "fire E"), (intr, "intr E"), (trap, "trapped E"), (r(TRAP), "exc E"), (r(EV), "ev E"), (r(DV), "dv E"), (r(DI), "dinst E"), (r(EPC), "epc E"), (r(DPC), "dpc E"), (r(ERVC), "short E"),
                 (pc, "pc E"), (pc2, "pc' E"), (writes, "writes E"), (data, "value E"), (rd, "dest E"), (s1, "s1 E"), (s2, "s2 E"), (cls, "cls (inst E)"), (sh, "shifts (inst E)"), (br, "branch (inst E)"), (jalr, "jalr (inst E)"),
                 (base, "base (inst E)"), (any_, "cover (inst E)"), (is_mret(o, w), "mret (inst E)"), (is_idle(o, w), "idle (inst E)"), (is_csr(o, w), "csrs (inst E)"), (f3, "f3 (inst E)"), (o.slice(w, 6, 0), "opc (inst E)"), (left, "now-left E"), (word, "now-part E"), (r(ACT), "busy E"), (n(ACT), "busy' E")): o.nick(x, y)
    for x, y in ((o.slice(w, 19, 15), "rs1 (inst E)"), (o.slice(w, 24, 20), "rs2 (inst E)")): o.nick(o.rf(r, x), f"rf E ({y})", "table before"); o.nick(x, y)
    # the register file: nothing changes unless an instruction retires and writes (x0 is set to 0 on the first clock out of reset)
    for i in range(32):
        keep = o.eq(n(f"rf{i}"), o.ite(o.both(writes, o.is_(rd, i)), data, r(f"rf{i}")))
        F[f"rf{i}"] = keep if i else o.either(r("_zz_5"), keep)
    # the class: what is written, where the program goes on
    F["class_writes"] = o.imp(o.both(fire, any_), o.eq(writes, o.no(o.either(o.nick(o.either(br, mret, idle), "silent (inst E)"), o.is_(rd, 0)))))
    uses = o.both(o.either(cls, br), o.either(fire, n(ACT)))                                        # the clocks that read the operands (a hazard makes others wait)
    F["src1"] = o.imp(uses, o.eq(s1, o.rf(r, o.slice(w, 19, 15))))
    F["src2"] = o.imp(uses, o.eq(s2, operand(o, r)))
    h = o.const(32, 1 << 31); one = lambda c: o.ite(c, o.const(32, 1), o.const(32, 0)); sb = o.both(o.bit(w, 5), o.bit(w, 30))
    for n_, k, c, v in (("add", 0, o.no(sb), o.add(s1, s2)), ("sub", 0, sb, o.sub(s1, s2)), ("slt", 2, None, one(o.ult(o.add(s1, h), o.add(s2, h)))), ("sltu", 3, None, one(o.ult(s1, s2))),
                        ("xor", 4, None, o.bxor(s1, s2)), ("or", 6, None, o.bor(s1, s2)), ("and", 7, None, o.band(s1, s2))):
        F["alu_" + n_] = o.imp(o.both(writes, cls, o.is_(f3, k), *([c] if c is not None else [])), o.eq(data, v))
    # a shift: one place a clock. `left` places are still to go, `word` is what they act on
    F["shift_none"] = o.imp(o.both(writes, sh, o.is_(amt, 0)), o.eq(data, s1))
    F["shift_last"] = o.imp(o.both(writes, sh, o.no(o.is_(amt, 0))), o.both(o.is_(left, 1), o.eq(data, sh1)))
    F["shift_more"] = o.imp(n(ACT), o.both(r(EV), sh, o.no(o.is_(left, 0)), o.eq(n(AMP), o.sub(left, o.const(5, 1))), o.eq(n(SHR), sh1), o.eq(n(E), w), o.no(fire)))
    # lui, auipc, and the links of the jumps
    upper = o.cat(o.slice(w, 31, 12), o.const(12, 0)); on = o.add(pc, length(o, r(ERVC))); even = o.no(o.bit(pc, 0))
    F["val_lui"] = o.imp(o.both(writes, op(o, w, 0x37)), o.eq(data, upper))
    F["val_auipc"] = o.imp(o.both(writes, op(o, w, 0x17)), o.eq(data, o.add(pc, upper)))
    F["val_link"] = o.imp(o.both(writes, o.either(jal, jalr)), o.eq(data, on))
    # where the program goes on. Jumps clear bit 0 of the sum: the same as the ISA's sum as long as the pc is even
    b = lambda u, l: o.slice(w, u, l); sign = lambda n: o.ite(o.bit(w, 31), o.const(n, -1), o.const(n, 0)); j = r(P0)
    imm_j, imm_b = o.cat(sign(11), b(31, 31), b(19, 12), b(20, 20), b(30, 21), o.const(1, 0)), o.cat(sign(19), b(31, 31), b(7, 7), b(30, 25), b(11, 8), o.const(1, 0))
    less = o.ite(o.either(o.is_(f3, 4), o.is_(f3, 5)), o.ult(o.add(s1, h), o.add(s2, h)), o.ult(s1, s2))
    take = o.cases(o.is_(f3, 0), o.eq(s1, s2), o.is_(f3, 1), o.no(o.eq(s1, s2)), o.either(o.is_(f3, 4), o.is_(f3, 6)), less, o.no(less))
    F["jalr_rs1"] = o.imp(o.both(fire, jalr), o.eq(j, o.rf(r, o.slice(w, 19, 15))))
    F["pc_on"] = o.imp(o.both(fire, onward(o, w)), o.eq(pc2, on))
    F["pc_sys"] = o.imp(o.both(fire, o.either(idle, csr)), o.eq(pc2, on))
    F["pc_jal"] = o.imp(o.both(fire, jal, even), o.eq(pc2, o.add(pc, imm_j)))
    F["pc_jalr"] = o.imp(o.both(fire, jalr), o.eq(pc2, o.cat(o.slice(o.add(j, imm_i(o, w)), 31, 1), o.const(1, 0))))
    F["pc_branch"] = o.imp(o.both(fire, br, even), o.eq(pc2, o.ite(take, o.add(pc, imm_b), on)))
    evens = lambda x: o.both(o.no(o.bit(x(DPC), 0)), o.imp(o.either(x(EV), x(TRAP)), o.no(o.bit(x(EPC), 0))))
    o.nick(evens(r), "even-now E"); o.nick(evens(n), "even-next E")
    F["even"] = o.imp(evens(r), evens(n))
    F["still_pc"] = o.imp(o.both(o.no(fire), o.no(trap)), o.eq(pc2, pc))
    # what retires is an instruction, and a load or store that retires is aligned. `addr`: its address, by the port that execute reads
    load, store = is_load(o, w), is_store(o, w); mem = o.either(load, store); port = o.nick(r(P0), "port E")
    addr = o.add(port, o.ite(o.bit(w, 5), imm_s(o, w), imm_i(o, w))); f2 = o.slice(w, 13, 12)
    crooked = o.cases(o.is_(f2, 1), o.bit(addr, 0), o.is_(f2, 2), o.no(o.is_(o.slice(addr, 1, 0), 0)), o.const(1, 0))
    for x, y in ((load, "loads (inst E)"), (store, "stores (inst E)"), (legal(o, w), "lawful (inst E)"), (legal(o, r(DI)), "lawful (dinst E)"), (addr, "addr E"), (crooked, "crooked E")): o.nick(x, y)
    F["fire_legal"] = o.imp(fire, legal(o, w))
    F["fire_aligned"] = o.imp(o.both(fire, mem), o.no(crooked))
    # an exception waits in decode (for the instruction at decode's pc), then in execute (for the instruction at `pc`), then is taken: each time
    # it was there already, or an instruction that should trap raises it, with its cause
    code, code2 = r(CODE), n(CODE); o.nick(code, "code E"); o.nick(code2, "code' E"); kept = o.eq(code2, code); waits = o.either(n(EXE), n(TRAP))
    bad_d = o.both(r(DV), o.no(legal(o, r(DI))), o.eq(code2, why(o, r(DI))))
    F["exc_d"] = o.imp(n(EXD), o.both(o.eq(n(DPC), r(DPC)), o.either(o.both(r(EXD), kept), bad_d)))
    F["exc_e"] = o.imp(waits, o.either(o.both(r(EXE), o.eq(pc2, pc), o.no(trap), o.no(fire), kept), o.both(o.either(o.both(r(EXD), kept), bad_d), o.eq(pc2, r(DPC))),
        o.both(r(EV), o.eq(pc2, r(EPC)), o.no(trap), o.no(fire), o.either(o.both(o.no(legal(o, w)), o.eq(code2, why(o, w))), o.both(mem, crooked, o.eq(code2, o.ite(load, o.const(4, 4), o.const(4, 6))))))))
    F["mem_port"] = o.imp(o.both(r(EV), mem, o.either(fire, waits, n(SENT))), o.eq(port, o.rf(r, o.slice(w, 19, 15))))
    md = o.nick(is_mul(o, w), "muls (inst E)")
    # the CSRs: most instructions leave them alone, and so does a clock on which nothing happens; mret; an interrupt
    q = "CsrPlugin_"
    for c in CSRS: F["keep_" + c.split("_", 1)[1]] = o.imp(o.both(o.no(trap), o.either(o.no(fire), base, idle, mem, md, *([mret] if "mstatus" not in c else []))), o.eq(n(c), r(c)))
    F["mret_does"] = o.imp(o.both(fire, mret), o.both(o.eq(pc2, o.cat(r(q + "mepc_base"), o.const(1, 0))), o.eq(n(q + "mstatus_MIE"), r(q + "mstatus_MPIE")), n(q + "mstatus_MPIE")))
    # CSR instructions: the word read, the word written, and where it goes. mip shows the lines of the clock before
    z = lambda k: o.const(k, 0); R = lambda x: r(q + x); num = o.slice(w, 31, 20); o.nick(num, "csr (inst E)"); f2 = o.slice(w, 13, 12)
    flags = lambda e, t_, s: o.cat(z(20), R(e), z(3), R(t_), z(3), R(s), z(3))
    old = o.cases(o.is_(num, 768), o.cat(z(19), o.const(2, 3), z(3), R("mstatus_MPIE"), z(3), R("mstatus_MIE"), z(3)), o.is_(num, 772), flags("mie_MEIE", "mie_MTIE", "mie_MSIE"),
                  o.is_(num, 773), o.cat(R("mtvec_base"), z(2)), o.is_(num, 833), o.cat(R("mepc_base"), z(1)), o.is_(num, 834), o.cat(R("mcause_interrupt"), z(27), R("mcause_exceptionCode")),
                  o.is_(num, 836), flags("mip_MEIP", "mip_MTIP", "mip_MSIP"), o.is_(num, 832), R("mscratch"), o.is_(num, 769), o.const(32, 0x40001104), z(32))
    src = o.ite(o.bit(w, 14), o.ext(o.slice(w, 19, 15), 32), r(P0)); new = o.cases(o.is_(f2, 1), src, o.is_(f2, 2), o.bor(old, src), o.band(old, o.bnot(src)))
    puts = o.either(o.is_(f2, 1), o.no(o.is_(o.slice(w, 19, 15), 0)))
    for x, y in ((old, "csr-old E"), (new, "csr-new E"), (puts, "csr-puts (inst E)")): o.nick(x, y)
    F["csr_src"] = o.imp(o.both(fire, csr, o.no(o.bit(w, 14))), o.eq(r(P0), o.rf(r, o.slice(w, 19, 15))))
    F["csr_value"] = o.imp(o.both(writes, csr, o.no(o.nick(counter(o, w), "counts (inst E)"))), o.eq(data, old))
    for c, k, u, l in (("mstatus_MIE", 768, 3, 3), ("mstatus_MPIE", 768, 7, 7), ("mie_MSIE", 772, 3, 3), ("mie_MTIE", 772, 7, 7), ("mie_MEIE", 772, 11, 11), ("mtvec_base", 773, 31, 2), ("mepc_base", 833, 31, 1),
                       ("mcause_interrupt", 834, 31, 31), ("mcause_exceptionCode", 834, 3, 0), ("mscratch", 832, 31, 0)):
        F["put_" + c] = o.imp(o.both(fire, csr), o.eq(n(q + c), o.ite(o.both(puts, o.is_(num, k)), o.slice(new, u, l), R(c))))
    # loads and stores: the value, where the program goes on
    F["ld_writes"] = o.imp(o.both(fire, load), o.eq(writes, o.no(o.is_(rd, 0)))); F["st_silent"] = o.imp(o.both(fire, store), o.no(writes))
    F["pc_mem"] = o.imp(o.both(fire, mem), o.eq(pc2, on))
    dat = o.inp("ddat"); a1, a0 = o.bit(addr, 1), o.bit(addr, 0); half = o.ite(a1, o.slice(dat, 31, 16), o.slice(dat, 15, 0)); byte = o.ite(a0, o.slice(half, 15, 8), o.slice(half, 7, 0))
    sx = lambda x: o.cat(o.ite(o.bit(x, o.w(x) - 1), o.const(32 - o.w(x), -1), o.const(32 - o.w(x), 0)), x); zx = lambda x: o.ext(x, 32)
    F["ld_value"] = o.imp(o.both(writes, load), o.eq(data, o.nick(o.cases(o.is_(f3, 0), sx(byte), o.is_(f3, 1), sx(half), o.is_(f3, 2), dat, o.is_(f3, 4), zx(byte), zx(half)), "ld-word E")))
    # the data bus. What the register holds stays until the answer, and one answer ends it: a request is one run of clocks with CYC up
    cyc, sent, ack = r(CYC), r(SENT), o.inp("dack"); began = o.both(n(CYC), o.no(cyc))
    for x, y in ((cyc, "asking E"), (sent, "sent E"), (n(SENT), "sent' E"), (ack, "acked E"), (began, "began E")): o.nick(x, y)
    F["bus_held"] = o.imp(o.both(cyc, o.no(ack)), o.both(n(CYC), *(o.eq(n(x), r(x)) for x in (WE, BA, BZ, BD_)))); F["bus_ends"] = o.imp(o.both(cyc, ack), o.no(n(CYC)))
    a = o.slice(r(BA), 1, 0); m4 = o.cases(o.is_(r(BZ), 0), o.const(4, 1), o.is_(r(BZ), 1), o.const(4, 3), o.const(4, 15)); up = lambda k: o.cat(o.slice(m4, 3 - k, 0), o.const(k, 0))
    F["bus_word"] = o.eq(o.out("dadr"), o.slice(r(BA), 31, 2))
    F["bus_lanes"] = o.eq(o.out("dsel"), o.ite(r(WE), o.cases(o.is_(a, 0), m4, o.is_(a, 1), up(1), o.is_(a, 2), up(2), up(3)), o.const(4, 15)))
    # a load asks once, and retires on the answer to that
    F["ld_asks"] = o.imp(o.both(began, o.no(fire)), o.both(r(EV), load, o.no(crooked), o.no(sent), n(SENT), o.no(n(WE)), o.eq(n(BA), addr)))
    F["ld_waits"] = o.imp(o.both(o.no(fire), o.no(began)), o.eq(n(SENT), sent)); F["ld_calm"] = o.imp(trap, o.both(o.no(sent), o.no(began), o.no(n(SENT))))
    F["ld_done"] = o.imp(o.both(fire, load), o.both(sent, ack, o.no(began))); F["sent_over"] = o.imp(fire, o.no(n(SENT)))
    F["sent_is"] = o.imp(sent, o.both(cyc, o.no(r(WE)), o.eq(r(BA), addr)))
    F["ld_stays"] = o.imp(sent, o.either(fire, n(CYC)))
    # a store asks as it retires; nothing else asks
    v = r(P1); rep = o.cases(o.is_(f2, 0), o.cat(*(o.slice(v, 7, 0),) * 4), o.is_(f2, 1), o.cat(*(o.slice(v, 15, 0),) * 2), v)
    F["st_asks"] = o.imp(o.both(fire, store), o.both(began, o.no(sent), n(WE), o.eq(n(BA), addr), o.eq(n(BZ), f2), o.eq(n(BD_), rep)))
    F["st_port"] = o.imp(o.both(fire, store), o.eq(v, o.rf(r, o.slice(w, 24, 20))))
    F["no_ask"] = o.imp(o.both(fire, o.no(mem)), o.both(o.no(began), o.no(sent)))
    # multiply and divide. The clock that takes the operands: signs off, for a product by moving b's sign to a
    m, d, a, b = mulw(o, w), divw(o, w), port, r(P1); neg = lambda x: o.sub(o.const(o.w(x), 0), x)
    s1 = o.either(o.is_(f3, 1), o.is_(f3, 2), o.is_(f3, 4), o.is_(f3, 6)); s2 = o.either(o.is_(f3, 1), o.is_(f3, 4), o.is_(f3, 6)); na, nb = o.both(s1, o.bit(a, 31)), o.both(s2, o.bit(b, 31))
    ok, ok2 = r(OK), n(OK); up, run = o.both(ok2, o.no(ok)), o.both(ok, ok2); one1 = lambda c: o.ite(c, o.const(1, 1), o.const(1, 0)); a33 = o.cat(one1(na), a); lo = lambda x: o.slice(x, 31, 0)
    for x, y in ((m, "mulw (inst E)"), (d, "divw (inst E)"), (b, "port2 E"), (na, "minus-a E"), (nb, "minus-b E"), (ok, "on-it E"), (ok2, "on-it' E"), (r(MC), "mul-at E"), (n(MC), "mul-at' E"), (r(DC), "div-at E"), (n(DC), "div-at' E"),
                 (r(MA), "ra E"), (n(MA), "ra' E"), (r(MB), "rb E"), (n(MB), "rb' E"), (r(ACC), "acc E"), (n(ACC), "acc' E"), (r(REV), "rev E"), (n(REV), "rev' E"), (r(DR), "quo E"), (n(DR), "quo' E")): o.nick(x, y)
    F["md_up"] = o.imp(up, o.both(r(EV), md, o.no(fire), o.eq(n(E), w), o.eq(a, o.rf(r, o.slice(w, 19, 15))), o.eq(b, o.rf(r, o.slice(w, 24, 20)))))
    F["md_up_b"] = o.imp(up, o.eq(n(MB), o.ite(nb, neg(b), b)))
    F["md_up_m"] = o.imp(o.both(up, m), o.both(o.is_(n(MC), 0), o.is_(n(ACC), 0), o.eq(n(MA), o.ite(nb, neg(a33), a33))))
    rem = o.bit(f3, 1); turned = o.ite(rem, na, o.ite(o.both(o.is_(b, 0), s2), o.const(1, 0), o.ite(na, o.no(nb), nb))); o.nick(turned, "turned E")
    F["md_up_d"] = o.imp(o.both(up, d), o.both(o.is_(n(DC), 0), o.is_(lo(n(ACC)), 0), o.eq(lo(n(MA)), o.ite(na, neg(a), a))))
    F["md_up_r"] = o.imp(o.both(up, d), o.eq(n(REV), one1(turned)))
    # each clock after that: one place
    F["md_run"] = o.imp(run, o.both(r(EV), o.no(fire), o.eq(n(E), w)))
    hi = o.slice(r(ACC), 64, 32); sx1 = lambda x: o.cat(o.bit(x, 32), x); s = o.add(sx1(hi), o.ite(o.bit(r(MB), 0), sx1(r(MA)), o.const(34, 0)))
    F["md_mul"] = o.imp(o.both(run, m), o.both(o.ult(r(MC), o.const(6, 32)), o.eq(n(MC), o.add(r(MC), o.const(6, 1))), o.eq(n(MA), r(MA)), o.eq(n(MB), o.ext(o.slice(r(MB), 31, 1), 32)), o.eq(n(ACC), o.cat(s, o.slice(r(ACC), 31, 1)))))
    rs = o.cat(lo(r(ACC)), o.bit(r(MA), 31)); den = o.ext(r(MB), 33); lt = o.ult(rs, den);
    F["md_div"] = o.imp(o.both(run, d, o.ult(r(DC), o.const(6, 32)), o.ult(lo(r(ACC)), r(MB))), o.both(o.eq(n(DC), o.add(r(DC), o.const(6, 1))), o.eq(n(MB), r(MB)), o.eq(n(REV), r(REV)),
                       o.eq(lo(n(MA)), o.cat(o.slice(r(MA), 30, 0), o.no(lt))), o.eq(lo(n(ACC)), lo(o.ite(lt, rs, o.sub(rs, den))))))
    F["md_div_0"] = o.imp(o.both(run, d, o.ult(r(DC), o.const(6, 32)), o.is_(r(MB), 0), o.no(o.bit(r(ACC), 31))), o.both(o.eq(n(DC), o.add(r(DC), o.const(6, 1))), o.eq(n(MB), r(MB)), o.eq(n(REV), r(REV)),
                         o.eq(lo(n(MA)), o.cat(o.slice(r(MA), 30, 0), o.const(1, 1))), o.eq(lo(n(ACC)), lo(rs))))
    v = o.ite(rem, lo(r(ACC)), lo(r(MA)))
    F["md_div_last"] = o.imp(o.both(run, d, o.is_(r(DC), 32)), o.both(o.is_(n(DC), 33), o.eq(n(DR), o.ite(r(REV), neg(v), v)))); F["md_div_over"] = o.imp(o.both(run, d), o.ult(r(DC), o.const(6, 33)))
    # the clock on which it retires
    F["md_mul_end"] = o.imp(o.both(writes, m), o.both(ok, o.is_(r(MC), 32), o.eq(data, o.ite(o.is_(o.slice(f3, 1, 0), 0), lo(r(ACC)), o.slice(r(ACC), 63, 32)))))
    F["md_div_end"] = o.imp(o.both(writes, d), o.both(ok, o.is_(r(DC), 33), o.eq(data, r(DR))))
    F["md_pc"] = o.imp(o.both(fire, md), o.eq(pc2, on)); F["md_writes"] = o.imp(o.both(fire, md), o.eq(writes, o.no(o.is_(rd, 0))))
    code = o.out(q + "interrupt_code")
    F["int_mepc"] = o.imp(trap, o.eq(o.cat(n(q + "mepc_base"), o.const(1, 0)), o.cat(o.slice(pc, 31, 1), o.const(1, 0)))); F["int_no_trap"] = o.imp(intr, o.no(r(TRAP)))
    F["int_cause"] = o.imp(intr, o.both(n(q + "mcause_interrupt"), o.eq(n(q + "mcause_exceptionCode"), code)))
    F["exc_cause"] = o.imp(o.both(r(TRAP), o.no(intr)), o.both(o.no(n(q + "mcause_interrupt")), o.eq(n(q + "mcause_exceptionCode"), r(CODE))))
    let = lambda x: o.both(r(q + "mie_M" + x + "IE"), r(q + "mip_M" + x + "IP")); mie = r(q + "mstatus_MIE")
    F["int_first"] = o.imp(intr, o.both(mie, o.ite(let("E"), o.is_(code, 11), o.ite(let("S"), o.is_(code, 3), o.both(let("T"), o.is_(code, 7))))))
    # while an interrupt may be taken nothing new comes into execute: the instruction that is there is the last one before it
    F["int_waits"] = o.imp(o.both(mie, o.either(let("E"), let("S"), let("T")), n(EV)), o.both(r(EV), o.no(fire)))
    F["int_mie"] = o.imp(trap, o.both(o.no(n(q + "mstatus_MIE")), o.eq(n(q + "mstatus_MPIE"), r(q + "mstatus_MIE"))))
    for c in ("mie_MSIE", "mie_MTIE", "mie_MEIE", "mtvec_base", "mscratch"): F["int_" + c] = o.imp(trap, o.eq(n(q + c), r(q + c)))
    F["trap_pc"] = o.imp(trap, o.eq(pc2, o.cat(r("CsrPlugin_mtvec_base"), o.const(2, 0))))
    return F
