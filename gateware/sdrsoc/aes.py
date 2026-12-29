# SPDX-License-Identifier: MIT
"""Aes128: a memory-mapped AES-128 encryption block for the soft core.

Wraps secworks' iterative AES core (rtl/aes/, BSD-2, vendored; its README.md there has the one change; encrypt path only, the
decipher replaced by rtl/aes_decipher_stub.v) as an Amaranth Instance. The firmware keeps BLE CCM
(CBC-MAC and CTR) in C and uses this block for the AES primitive only (the firmware's ble/driver/src/ccm_hw.c).

Register map (byte offsets from the block's base, which is IO page 7 of the SoC; all 32-bit, word accesses only):
  0x00-0x0C  KEY0..3     W   key bytes 4i..4i+3 (write-only: reads 0)
  0x10-0x1C  BLOCK0..3   RW  input block bytes 4i..4i+3
  0x20       CTRL        W   [0] INIT: expand KEY; [1] NEXT: encrypt BLOCK. Both: INIT, then NEXT. Requests are
                             queued (one of each) until the core is idle, so firmware may write KEY, BLOCK and
                             CTRL = 3 back to back and then poll STATUS.VALID once.
  0x24       STATUS      R   [0] READY: core idle and nothing queued; [1] VALID: RESULT holds E(KEY, BLOCK) of the
                             last NEXT (cleared when a request is queued)
  0x28       ID          R   0x41455331 ("AES1")
  0x30-0x3C  RESULT0..3  R   output block bytes 4i..4i+3 (0 while not VALID)

Byte order: word i carries bytes 4i..4i+3 of the 16-byte key/block/result with byte 4i in bits [7:0]. On the
little-endian RV32 core that is exactly what four 32-bit loads/stores of a 16-byte buffer in memory order give
(`((uint32_t *)buf)[i]`), so CCM's counter blocks and CBC-MAC state move in and out with no byte shuffling. Byte 0
is the first byte of the FIPS-197 byte sequence (the "00" of 00112233...). secworks' core is big-endian
(block[127:120] = byte 0); the wrapper reverses bytes on the way in and out.

Rules: write KEY only while READY (the key schedule reads KEY during expansion); BLOCK is latched by the core one
clock after NEXT is delivered, so writing the next BLOCK while VALID is 0 is safe once the previous NEXT has been
accepted (READY went 0) -- firmware that polls VALID before touching BLOCK never needs to think about it.

Bus side: a plain register interface in the `sync` domain: addr (word index 0..15), wdata, we (one clock per
write); rdata is combinational from addr (the SoC registers it, as it does for its other IO). No wait states.
"""
from pathlib import Path

from amaranth import *

HERE = Path(__file__).resolve().parent
RTL = HERE / "rtl"
AES_ID = 0x41455331

# word indices
KEY0, BLOCK0, CTRL, STATUS, ID, RESULT0 = 0, 4, 8, 9, 10, 12
CTRL_INIT, CTRL_NEXT = 1, 2
ST_READY, ST_VALID = 1, 2


def verilog_files():
    """The Verilog sources an Aes128 needs at synthesis (vendored core + our decipher stub)."""
    return [RTL / "aes" / f for f in ("aes_core.v", "aes_encipher_block.v", "aes_key_mem.v", "aes_sbox.v")] + \
        [RTL / "aes_decipher_stub.v"]


def _bytes_be(words):
    """4 x 32-bit words (byte 4i in word i bits [7:0]) -> secworks' 128-bit big-endian vector (byte 0 at top)."""
    return Cat(*[words[k // 4][8 * (k % 4):8 * (k % 4) + 8] for k in reversed(range(16))])


class Aes128(Elaboratable):
    def __init__(self):
        self.addr = Signal(4)
        self.wdata = Signal(32)
        self.we = Signal()
        self.rdata = Signal(32)
        # status for an interrupt line or a probe (optional)
        self.ready = Signal()
        self.valid = Signal()

    def ports(self):
        return [self.addr, self.wdata, self.we, self.rdata, self.ready, self.valid]

    def elaborate(self, platform):
        m = Module()
        key = [Signal(32, name=f"key{i}") for i in range(4)]
        blk = [Signal(32, name=f"block{i}") for i in range(4)]
        for i in range(4):
            with m.If(self.we & (self.addr == KEY0 + i)):
                m.d.sync += key[i].eq(self.wdata)
            with m.If(self.we & (self.addr == BLOCK0 + i)):
                m.d.sync += blk[i].eq(self.wdata)

        core_ready = Signal(); core_valid = Signal(); core_result = Signal(128)
        init = Signal(); nxt = Signal()
        pend_init = Signal(); pend_next = Signal()
        wr_ctrl = self.we & (self.addr == CTRL)
        # deliver one queued request per idle clock, INIT first; the core samples init/next only in its idle state
        m.d.comb += [init.eq(core_ready & pend_init), nxt.eq(core_ready & ~pend_init & pend_next)]
        m.d.sync += [pend_init.eq((pend_init & ~init) | (wr_ctrl & self.wdata[0])),
                     pend_next.eq((pend_next & ~nxt) | (wr_ctrl & self.wdata[1]))]

        # secworks' core resets asynchronously, active low: drive it from a flop, never from logic
        rst_n = Signal(init=0)
        m.d.sync += rst_n.eq(1)

        m.submodules.core = Instance(
            "aes_core",
            i_clk=ClockSignal(), i_reset_n=rst_n,
            i_encdec=C(1, 1), i_keylen=C(0, 1),          # encrypt, AES-128 (key[255:128])
            i_init=init, i_next=nxt,
            i_key=Cat(C(0, 128), _bytes_be(key)), i_block=_bytes_be(blk),
            o_ready=core_ready, o_result=core_result, o_result_valid=core_valid,
        )

        idle = core_ready & ~pend_init & ~pend_next
        m.d.comb += [self.ready.eq(idle), self.valid.eq(core_valid & ~pend_init & ~pend_next)]
        res = [Signal(32, name=f"result{i}") for i in range(4)]
        for i in range(4):                               # result byte 4i+j = core_result[127-8(4i+j) -: 8]
            m.d.comb += res[i].eq(Cat(*[core_result[120 - 8 * (4 * i + j):128 - 8 * (4 * i + j)] for j in range(4)]))
        with m.Switch(self.addr):
            for i in range(4):
                with m.Case(BLOCK0 + i): m.d.comb += self.rdata.eq(blk[i])
                with m.Case(RESULT0 + i): m.d.comb += self.rdata.eq(res[i])
            with m.Case(STATUS): m.d.comb += self.rdata.eq(Cat(self.ready, self.valid))
            with m.Case(ID): m.d.comb += self.rdata.eq(AES_ID)
        return m
