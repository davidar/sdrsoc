# SPDX-License-Identifier: MIT
"""Soc: a VexRiscv core with 256 KB of block RAM and the peripherals that the firmware (../../firmware: NimBLE's controller and
OpenThread's RCP) needs, inside the radio's clock domain. Where a comment gives a time in clocks or a rate, the clock is 120 MHz
and the radio's sample rate 60 MS/s, which is what the firmware is written for.

The core is one of cores/manifest.json (cores.py here); all have the same ports. "stock" is LiteX's "IMACDebug" configuration: 5
stages, 4 KB I-cache, 4 KB write-through D-cache (bit 31 set = uncached IO), single-cycle multiplier, iterative divider,
machine-mode CSRs with timer / software / external interrupts, and the VexRiscv debug bus (halt, step, reset, instruction
injection), which the host drives with op_debug words. The external interrupt is one line, gated by mie.MEIE and by SOC_IRQ_EN.

The registers are described in iface.rdl; the firmware's include/sdrsoc/regs.h says more about what most of them do. IO page 9 is in
otrcp_regs.py.

The radio around it is described by one argument, Soc(radio=RadioPort(...)) (radio.py): opcodes, source ids, rates, slot counts and
the bits no CPU word may carry. Nothing in this file knows a particular radio's numbers.

Host interface (command words in, packet words out; the opcodes and source ids are the RadioPort's):
  op_mailbox     [7:0] byte to the CPU, [8] end-of-packet mark (SOC_MBX_RX bit 9)   (dropped + counted if not running)
  op_control     [0] run (0: core and peripherals held in reset; the reset state), [1] status report now,
                 [7] leave run as it is (a report-only command is op_control << 24 | 0x82)
  op_load        [23:22] op: 0 word address = [15:0]; 1 staging[15:0] = [15:0]; 2 staging[31:16] = [15:0] and
                 write staging to RAM[address++] (only while not running); 3 staging[31:16] = [15:0] (no write)
  op_debug       debug bus access: [7:0] address, [8] write (data = staging); answered by two kind-3 words
  Source src_mailbox, never kind 0: kind 1 data byte [7:0]; kind 2 end of packet, [15:0] bytes since the last one
  (mod 2^16); kind 3 report: [23:20] type, [19:16] index, [15:0] value (type 0 status, 1/2 debug response lo/hi).
  Status, by index: 0 flags ([0] run, [1] halted, [2] nothing to send, [3] CPU command words waiting); 1 mailbox bytes waiting for
  the CPU; 2 mailbox bytes dropped; 3 bytes accepted for the CPU, 4 read by it; 5 entries (bytes and end marks) written by the CPU,
  6 sent. 2-6 wrap at 16 bits.
"""
import functools, operator
from amaranth import *
from amaranth.lib import memory
from amaranth.lib.fifo import SyncFIFOBuffered, SyncFIFO
from pathlib import Path

from . import cores, iface
from types import SimpleNamespace
from .radio import CAPTURE_BUF_MAX, CAPTURE_KINDS, CAPTURES_MAX, RadioPort

KIND_DATA, KIND_EOP, KIND_REPORT = 1, 2, 3
REP_STATUS, REP_DBG_LO, REP_DBG_HI = 0, 1, 2


def verilog_files(core="stock", aes="aes128"):
    """The Verilog sources a Soc with these options needs beside its own netlist: the core, and the AES block's RTL. (A trng_module
    is the design's to supply.)"""
    from .aes import verilog_files as aes_files
    return [cores.path(core), *(aes_files() if aes == "aes128" else [])]


SOC_ID = iface.REG["SYS_ID"].reset               # a historical value; the firmware and the host check it (regs.h SOC_SYS_ID_VALUE)

AES_PAGE = iface.page("aes")                     # Aes128's 16 registers, or AesCcm (aes="aesccm")
NET_PAGE = iface.page("net")                     # Soc(net=True): the external IO page, a network block outside this Soc
RAM_BASE, IO_BASE = 0x0000_0000, iface.IO_BASE
# Offsets from IO_BASE, from iface.rdl. regs.h has the SOC_* names as they are, and those X_* that the firmware uses as SOC_X_*. IO page 9
# is otrcp_regs.MAP.
MAP = iface.offsets("sys", "tmr", "mbx", "cmd", "rxc", "txr", "rng", "aes", "net", "cap")
# SOC_IRQ_* bits (regs.h) and this SoC's extras
IRQ_RX_HDR, IRQ_RX_END, IRQ_RX_WFR, IRQ_TX_RES, IRQ_MBOX_RX, IRQ_MBOX_TX = (
    iface.IRQ["IRQ_" + n] for n in ("RX_HDR", "RX_END", "RX_WFR", "TX_RES", "MBOX_RX", "MBOX_TX"))
X_IRQ_CMD_IDLE = iface.IRQ["X_IRQ_CMD_IDLE"]     # level: command FIFO empty
X_IRQ_NET_RX = iface.IRQ["X_IRQ_NET_RX"]         # level: the network block has a frame ready (Soc(net=True); 0 otherwise)
X_IRQ_GENERIC0 = iface.IRQ["X_IRQ_GENERIC"]      # the first of 8: Soc.irq lines, rising edges latched (W1C by IRQ_ACK)
LATCHED = (1 << IRQ_RX_HDR) | (1 << IRQ_RX_END) | (1 << IRQ_RX_WFR) | (0xFF << X_IRQ_GENERIC0)
RXC_BUF_LEN = 4 * iface.REG["RXC_BUF"].n
# a capture's registers from its CTRL: the BLE one's (SOC_RXC_*) and, CAP_STEP apart, the radio's others (X_CAP_*), which add INFO
CAP_REG = {n: MAP["X_CAP_" + n] - MAP["X_CAP_CTRL"] for n in ("CTRL", "OPEN", "CLOSE", "ARM", "STATUS", "SOF", "EOF", "RSSI", "INFO", "BUF")}
assert all(MAP["SOC_RXC_" + n] - MAP["SOC_RXC_CTRL"] == o for n, o in CAP_REG.items() if n != "INFO")
CAP_STEP = 0x800
assert 4 * iface.REG["X_CAP_BUF"].n == CAPTURE_BUF_MAX and CAP_REG["BUF"] + CAPTURE_BUF_MAX <= CAP_STEP
assert MAP["X_CAP_CTRL"] + CAP_STEP * CAPTURES_MAX == MAP["X_CAP_CTRL"] + iface.MAP.windows["cap"].size
# X_SYS_STATUS bits (driven by the radio): [0] the BLE TX scale is present (BLE_SET [21:16] = attenuation in dB). The firmware reads it before believing its own attenuation.
X_SYS_STATUS_BLE_TXSCALE = iface.bits("X_SYS_STATUS", "ble_txscale")
# [1] the timed BLE transmitter's bank takes a whole 257-byte frame and every arm command empties it (without the bit:
# 256 at most, and a refused frame's bytes lead the next one). The firmware drops its workarounds and offers 251 octets.
X_SYS_STATUS_BLE_BANK257 = iface.bits("X_SYS_STATUS", "ble_bank257")
TX_DEPTH, RX_DEPTH, CMD_DEPTH, TXR_DEPTH = 512, 1024, 64, 8
RNG_DEPTH, RAW_DEPTH = 64, 16                   # TRNG byte FIFO (SOC_RNG) and raw-word FIFO (SOC_RNG_RAW)
TRNG_DEC_RESET, TRNG_SETTLE_RESET = iface.REG["RNG_DEC"].reset, iface.REG["RNG_SETTLE"].reset
# eb=True (the Etherbone bus port): injected on a resume / step after RAM writes under the halted core, in order:
# fence.i (the I-cache, IBusCachedPlugin FLUSH_ALL) and VexRiscv's D-cache flush (funct3 5 on MISC-MEM,
# DBusCachedPlugin's MANAGEMENT; LiteX's flush_cpu_dcache), each followed by polls of debug address 0 until [2]
# (pipeline busy) clears, then FLUSH_SETTLE clocks (the I-cache's 128-line flush counter is not in [2]: in simulation a step
# issued within ~120 clocks of a fence.i ran away instead of halting). Why the D-cache flush: in simulation a plain resume, and
# wishbone-tool's own flush (fence.i + 3 nops), leave the firmware reading stale data; 0x500F makes the write visible. A hold
# (run 0) needs nothing: the core's reset flushes both.
FLUSH_OPS = (0x0000100F, 0x0000500F)
FLUSH_SETTLE = 255
DBG_TIMEOUT = 1023                               # clocks an Etherbone debug access may wait for the debug bus
# Soc(eb=True)'s port as the modules around the Soc carry it (name, direction seen from the Soc's side, width);
# soc_mbx_room is Soc.mbx_room
SOC_EB_PORTS = [("xb_req", "i", 1), ("xb_dbg", "i", 1), ("xb_we", "i", 1), ("xb_addr", "i", 16), ("xb_wdata", "i", 32),
                ("xb_sel", "i", 4), ("xb_ack", "o", 1), ("xb_err", "o", 1), ("xb_rdata", "o", 32),
                ("soc_mbx_room", "o", 1)]
MBX_SLACK = 32                                   # mailbox bytes kept free for op_mailbox words in flight (mbx_room)
SPACING_DEFAULT = iface.REG["X_MBX_TX_SPACING"].reset      # clocks between the SoC's packet words (1.9 M words/s at most)


def load_firmware(path, words=65536):
    """A .bin (little-endian) or .hex ($readmemh, one 32-bit word per line) file -> list of words."""
    p = Path(path)
    if p.suffix == ".hex":
        w = [int(x, 16) for x in p.read_text().split()]
    else:
        b = p.read_bytes(); b += b"\0" * (-len(b) % 4)
        w = [int.from_bytes(b[k:k + 4], "little") for k in range(0, len(b), 4)]
    assert len(w) <= words, f"firmware {len(w)} words > RAM {words}"
    return w


def _any(terms):
    """a | b | ... in the order given; 0 for none"""
    terms = list(terms)
    return functools.reduce(operator.or_, terms) if terms else C(0, 1)


def _in(x, ranges):
    """x lies in one of the (first, last) ranges"""
    return _any((x <= b) if a == 0 else (x >= a) & (x <= b) for a, b in ranges)


def _radio(radio):
    if not isinstance(radio, RadioPort):
        raise TypeError(f"radio must be an sdrsoc.radio.RadioPort, not {radio!r}")
    return radio


class CmdMerge(Elaboratable):
    """The radio's command bus shared by the host and the CPU (all `sync`, the radio's clock).

    SAFETY: a CPU word leaves without the bits radio.cpu_forbidden_bits names for its opcode; host words pass as they are. The
    use it was made for: only the host may lift the transmitter's duty limit.

    Host words have priority. One goes straight out when the bus is free and nothing older is queued; otherwise it
    waits in a FIFO of HOST_DEPTH words (a one-word skid register is not enough: a
    third host word arriving inside an exclusive word's quiet time overwrites it). The CPU's
    words (its command FIFO, cpu_cmd/cpu_rdy/cpu_take) go out only when the bus is free and no host word waits.
    After any of radio.exclusive_ops the bus stays free for 3 clocks (these words carry three bytes, and the radio takes one a
    clock), whoever sent it.

    host_ready (registered) is high while the FIFO holds at most HOST_DEPTH - HOST_SLACK words; the host side
    stops issuing words while it is low. HOST_SLACK covers the words that
    can already be on their way when the flag drops: the flag's register here, and up to three registers in a host side that
    runs at half this clock, at most one host word per clock of its own (= two of these
    clocks), so 4 words; 8 is double that. host_lost counts words that arrived to a full FIFO: 0 unless a source
    ignored host_ready.

    Throughput: host words arrive at most every second clock (one per clock of such a host side); the FIFO drains one
    per clock, or one per 4 clocks for exclusive words, so a stream of those at that rate fills it and host_ready
    throttles the source to one every two of its clocks.
    """
    HOST_DEPTH = 16
    HOST_SLACK = 8

    def __init__(self, radio, tag=False):
        self.radio = _radio(radio)
        self.tag = tag                            # tag=True: out_cpu (1 = the word on `out` is the CPU's; Soc(otrcp=True))
        if tag:
            self.out_cpu = Signal()
        self.host_cmd = Signal(32); self.host_stb = Signal()
        self.cpu_cmd = Signal(32); self.cpu_rdy = Signal(); self.cpu_take = Signal()
        self.out = Signal(32); self.out_stb = Signal()
        self.host_ready = Signal(init=1); self.host_lost = Signal(16)
        self.level = Signal(range(self.HOST_DEPTH + 1))

    def elaborate(self, platform):
        m = Module()
        m.submodules.hf = hf = SyncFIFO(width=32, depth=self.HOST_DEPTH)
        hold = Signal(2)                          # clocks the bus must stay free
        free = hold == 0
        is_p3 = lambda w: _any(w[24:32] == o for o in self.radio.exclusive_ops)
        hs, hc = self.host_stb, self.host_cmd
        out, out_stb = self.out, self.out_stb
        m.d.comb += [hf.w_data.eq(hc), self.level.eq(hf.level)]
        with m.If(free & hf.r_rdy):               # the oldest queued host word; a new one queues behind it
            m.d.comb += [out.eq(hf.r_data), out_stb.eq(1), hf.r_en.eq(1), hf.w_en.eq(hs)]
        with m.Elif(hs):
            with m.If(free):                      # nothing queued: straight through, no added latency
                m.d.comb += [out.eq(hc), out_stb.eq(1)]
            with m.Else():
                m.d.comb += hf.w_en.eq(1)
        with m.Elif(free & self.cpu_rdy):
            cw = allowed = self.cpu_cmd           # without the bits no CPU word may carry (class docstring, SAFETY)
            for o, bits in self.radio.cpu_forbidden_bits:
                allowed = Mux(cw[24:32] == o, cw & ~Const(bits, 32), allowed)
            m.d.comb += [out.eq(allowed), out_stb.eq(1), self.cpu_take.eq(1)]
            if self.tag:
                m.d.comb += self.out_cpu.eq(1)
        with m.If(hf.w_en & ~hf.w_rdy):
            m.d.sync += self.host_lost.eq(self.host_lost + 1)
        with m.If(out_stb):
            m.d.sync += hold.eq(Mux(is_p3(out), 3, 0))
        with m.Elif(~free):
            m.d.sync += hold.eq(hold - 1)
        m.d.sync += self.host_ready.eq(hf.level <= self.HOST_DEPTH - self.HOST_SLACK)
        return m


class Soc(Elaboratable):
    """radio (required): the RadioPort this SoC is built for (radio.py). firmware: a .bin or .hex file or a list of words, the RAM's
    contents at power-up; without it the host loads the RAM (op_load).

    Ports (all in the `sync` domain; the radio around it wires them):
      host_cmd/host_stb    In   the host's command words
      host_ready           Out  back-pressure for that input (CmdMerge: its host FIFO has room for the words in flight)
      host_lost            Out  host words dropped because the FIFO was full (16-bit, wraps; 0 unless ready was ignored)
      cmd_out/cmd_out_stb  Out  host commands merged with the CPU's, into the radio's command register
      now (24), now_stb    In   the radio's sample stamp and its input strobe (one per sample)
      adc_lsb              In   not used (it was noise for the RNG)
      rx_sof/rx_stb/rx_data/rx_eof/rx_crc/rx_rssi  In  per BLE position (radio.ble_positions of them), for the RX capture
      captures[name].sof/stb/data/eof/crc/rssi     In  the same for each CapturePort of radio.captures, which gets a capture of its
                           own (ports cap_<name>_sof ...; registers X_CAP_* of capture 1 up, X_SYS_CAPTURES, X_IRQ_CAP)
      ll_word/ll_stb       In   the radio's packet words as they leave it, for the TX-result FIFO (radio.src_ble_result)
      irq (8), status (32) In; gpio_out (32) Out
      word (32) / valid Out, ready In: the SoC's packet words, for the lowest-priority slot of the radio's output
      net=True adds the external IO page NET_PAGE (IO_BASE + 0x8000; a network block outside sits on it):
      xio_addr (10, word index) / xio_wdata (32) / xio_we / xio_re Out (one-clock strobes; xio_we only when not
      stalled), xio_rdata (32) In (valid the clock after xio_re), xio_stall In (holds a write; the bus access waits),
      xio_irq In (level, SOC_IRQ_PEND bit X_IRQ_NET_RX); `run` Out is to reset that block's CPU side with the core.
      eb=True adds the Etherbone bus port (made for the bridge of an Etherbone slave; any
      other master will do): xb_req In (one-clock pulse; xb_dbg / xb_we / xb_addr (16) / xb_wdata / xb_sel (4) In,
      held from the pulse until the answer), answered by a one-clock xb_ack or xb_err pulse (Out) with xb_rdata (Out,
      valid with the pulse), never in the pulse's own clock. xb_dbg 0: RAM word xb_addr through port B with byte
      enables xb_sel, only while the core is held (run 0) or halted by the debug plugin (else xb_err); it waits for a
      clock in which neither the data bus nor op_load uses port B. xb_dbg 1: one debug-bus access at address
      xb_addr[7:0] (LiteX layout), after any op_debug access in progress; a resume or step (a write of bit 25 or bit 4 to
      address 0) after RAM writes under the halted core first flushes the D-cache and the I-cache by injection
      (FLUSH_OPS). An access the debug bus does not take within DBG_TIMEOUT clocks answers xb_err. mbx_room Out: the
      CPU mailbox has room for the words already on their way (MBX_SLACK), or the core is held (its bytes are dropped
      and counted): back-pressure for the block that delivers HCI bytes.
      aes="aesccm": page 7 carries amaranth_ble.ccm's AesCcm (Aes128's 16 ECB registers at the same offsets + the
      BLE CCM engine and its PDU buffer at 0x7400) instead of Aes128 (aes="aes128", the default).
      otrcp=True adds IO page 9: the read paths, the event FIFO, the transmit buffer's owner flag and the second mailbox that
      OpenThread's RCP needs (otrcp_regs.py), with the ports of otr_ports(). zthread=True: tells the firmware (X_OTR_CAPS [7])
      that the radio has the Thread block, timed transmission and enhanced acknowledgments (radio.guard_op_ranges).
      wdt_feed=True adds register X_SYS_WDT_FEED and the output wdt_feed: 4 toggles, one per core index, each edge one feed of
      the watchdogs outside that gate the transmitters this index owns: 0 BLE, 1 802.15.4, 2 the network (none), 3 spare. A radio
      around one core maps every class to bit 0. The firmware tests [8] of the register at run time.
      trng: "xilinx", the rings of amaranth_crypto.trng.RingOscTrng in LUTs (their constraints are in its README), or "model", its
      stand-in for simulators, WHICH IS NOT RANDOM. trng_module="NAME" puts an instance of the Verilog module NAME there
      instead, which the design supplies: RingOscTrng's ports, with clk and rst.
      core: a name in cores.CORES.
    """

    def __init__(self, firmware=None, ram_words=65536, *, radio, net=False, aes="aes128", eb=False,
                 otrcp=False, zthread=False, trng="xilinx", trng_module=None, wdt_feed=False, core="stock"):
        self.radio = _radio(radio)
        nble = radio.ble_positions
        self.core = cores.module(core)
        assert aes in ("aes128", "aesccm"), aes
        assert trng in ("xilinx", "model"), trng
        self.trng = trng; self.trng_module = trng_module
        self.aes = aes
        assert ram_words & (ram_words - 1) == 0 and ram_words <= 65536
        self.ram_words = ram_words
        self.init = load_firmware(firmware, ram_words) if isinstance(firmware, (str, Path)) else list(firmware or [])
        self.host_cmd = Signal(32); self.host_stb = Signal()
        self.host_ready = Signal(init=1)          # Out: the host may send (CmdMerge's FIFO has room)
        self.host_lost = Signal(16)               # Out: host words that found the FIFO full (wraps; never expected)
        self.cmd_out = Signal(32); self.cmd_out_stb = Signal()
        self.now = Signal(24); self.now_stb = Signal(); self.adc_lsb = Signal(2)
        self.rx_sof = Signal(nble); self.rx_stb = Signal(nble); self.rx_eof = Signal(nble); self.rx_crc = Signal(nble)
        self.rx_data = [Signal(8, name=f"rx_data{k}") for k in range(nble)]
        self.rx_rssi = [Signal(16, name=f"rx_rssi{k}") for k in range(nble)]
        self.captures = {c.name: SimpleNamespace(                    # In: as rx_*, for each of radio.captures
            sof=Signal(c.positions, name=f"cap_{c.name}_sof"), stb=Signal(c.positions, name=f"cap_{c.name}_stb"),
            eof=Signal(c.positions, name=f"cap_{c.name}_eof"), crc=Signal(c.positions, name=f"cap_{c.name}_crc"),
            data=[Signal(8, name=f"cap_{c.name}_data{k}") for k in range(c.positions)],
            rssi=[Signal(16, name=f"cap_{c.name}_rssi{k}") for k in range(c.positions)]) for c in radio.captures}
        self.ll_word = Signal(32); self.ll_stb = Signal()
        self.irq = Signal(8); self.status = Signal(32); self.gpio_out = Signal(32)
        self.word = Signal(32); self.valid = Signal(); self.ready = Signal()
        self.run = Signal(); self.halted = Signal()
        self.net = net
        self.xio_addr = Signal(10); self.xio_wdata = Signal(32); self.xio_we = Signal(); self.xio_re = Signal()
        self.xio_rdata = Signal(32); self.xio_stall = Signal(); self.xio_irq = Signal()
        self.eb = eb
        self.xb_req = Signal(); self.xb_dbg = Signal(); self.xb_we = Signal(); self.xb_addr = Signal(16)
        self.xb_wdata = Signal(32); self.xb_sel = Signal(4)
        self.xb_ack = Signal(); self.xb_err = Signal(); self.xb_rdata = Signal(32)
        self.mbx_room = Signal(init=1)
        self.wdt_feed_on = bool(wdt_feed)
        self.wdt_feed = Signal(4)
        self.otrcp = otrcp
        self.zthread = zthread                    # X_OTR_CAPS [7]
        if otrcp:
            nz = radio.zigbee_slots
            self.z_sof = Signal(nz); self.z_stb = Signal(nz); self.z_eof = Signal(nz); self.z_crc = Signal(nz)
            self.z_ar = Signal(nz)
            self.z_data = [Signal(8, name=f"z_data{k}") for k in range(nz)]
            self.z_rssi = [Signal(8, name=f"z_rssi{k}") for k in range(nz)]
            self.z_energy = [Signal(8, name=f"z_energy{k}") for k in range(nz)]
            self.z_ack_cap = Signal(); self.z_ack_slot = Signal(4); self.z_ack_fp = Signal()
            self.tx_active = Signal()
            self.mac_word = Signal(32); self.mac_stb = Signal()
            self.buf_idle = Signal(init=1); self.buf_active = Signal()
            self.lo_away_hw = Signal()
            self.otr_refused_go = Signal()        # Out: a host word of radio.go_ops refused (for the radio to report)
            self.spl_room = Signal(init=1)        # Out: the Spinel mailbox has room (or the core is held)
            self.otr_stat = Signal(32)            # Out: status for the host: [0] owned, [1] guard on, [2] host's
                                                  # LO-away bit, [3] LO away, [15:8] lapses, [31:16] host words refused
            # in the netlist these two are called rx_gain and flags2
            self.gain_index = Signal(8, name="rx_gain")      # In: the receive gain index, [7] valid [6:0] index: X_OTR_RXGAIN
            self.capabilities = Signal(32, name="flags2")    # In: the radio's capability word (a build constant): X_OTR_FLAGS2

    def xb_ports(self):
        return [self.xb_req, self.xb_dbg, self.xb_we, self.xb_addr, self.xb_wdata, self.xb_sel, self.xb_ack,
                self.xb_err, self.xb_rdata, self.mbx_room]

    def otr_ports(self):
        return [self.z_sof, self.z_stb, self.z_eof, self.z_crc, self.z_ar, *self.z_data, *self.z_rssi, *self.z_energy,
                self.z_ack_cap, self.z_ack_slot, self.z_ack_fp, self.tx_active, self.mac_word, self.mac_stb,
                self.buf_idle, self.buf_active, self.lo_away_hw, self.otr_refused_go, self.spl_room, self.otr_stat,
                self.gain_index, self.capabilities]

    def xio_ports(self):
        return [self.xio_addr, self.xio_wdata, self.xio_we, self.xio_re, self.xio_rdata, self.xio_stall, self.xio_irq]

    def ports(self):
        return [self.host_cmd, self.host_stb, self.host_ready, self.host_lost, self.cmd_out, self.cmd_out_stb, self.now, self.now_stb, self.adc_lsb,
                self.rx_sof, self.rx_stb, self.rx_eof, self.rx_crc, *self.rx_data, *self.rx_rssi,
                *(s for x in self.captures.values() for s in (x.sof, x.stb, x.eof, x.crc, *x.data, *x.rssi)), self.ll_word,
                self.ll_stb, self.irq, self.status, self.gpio_out, self.word, self.valid, self.ready, self.run,
                self.halted] + (self.xio_ports() if self.net else []) + (self.xb_ports() if self.eb else []) \
            + (self.otr_ports() if self.otrcp else []) + ([self.wdt_feed] if self.wdt_feed_on else [])

    def elaborate(self, platform):
        m = Module()
        hc, hs = self.host_cmd, self.host_stb
        op = hc[24:32]
        hit = lambda o: hs & (op == o)
        P = self.radio
        US_STROBES, SRC_SOC = P.stamps_per_us, P.src_mailbox

        # ---- control: run, loader, debug staging (outside the run reset) ------------------------------------
        run = Signal()                            # the core starts held: op_control run (images, benches)
        m.d.comb += self.run.eq(run)
        with m.If(hit(P.op_control) & ~hc[7]):
            m.d.sync += run.eq(hc[0])
        rep_req = hit(P.op_control) & hc[1]
        stage = Signal(32); ld_addr = Signal(16); ld_we = Signal()
        with m.If(hit(P.op_load)):
            with m.Switch(hc[22:24]):
                with m.Case(0): m.d.sync += ld_addr.eq(hc[0:16])
                with m.Case(1): m.d.sync += stage[0:16].eq(hc[0:16])
                with m.Case(2): m.d.sync += [stage[16:32].eq(hc[0:16]), ld_we.eq(~run)]
                with m.Case(3): m.d.sync += stage[16:32].eq(hc[0:16])
        with m.If(ld_we):
            m.d.sync += [ld_we.eq(0), ld_addr.eq(ld_addr + 1)]

        # domain `soc`: the sync clock, reset also while not running (peripheral state, FIFOs)
        m.domains.soc = ClockDomain("soc", local=True)
        m.d.comb += [ClockSignal("soc").eq(ClockSignal()), ResetSignal("soc").eq(ResetSignal() | ~run)]

        # ---- RAM: port A instruction bus (read), port B data bus or loader (read/write, byte enables) ----------
        aw = (self.ram_words - 1).bit_length()
        m.submodules.ram = ram = memory.Memory(shape=32, depth=self.ram_words, init=self.init)
        rd_a = ram.read_port()
        wr_b = ram.write_port(granularity=8)
        rd_b = ram.read_port(transparent_for=())

        # ---- the core -----------------------------------------------------------------------------------------
        core_rst = Signal(); dbg_reset_out = Signal()
        m.d.comb += core_rst.eq(~run | dbg_reset_out)
        i = {k: Signal(w, name=f"ibus_{k}") for k, w in (("cyc", 1), ("stb", 1), ("ack", 1), ("adr", 30), ("dat_r", 32))}
        d = {k: Signal(w, name=f"dbus_{k}") for k, w in (("cyc", 1), ("stb", 1), ("ack", 1), ("we", 1), ("adr", 30),
                                                            ("dat_r", 32), ("dat_w", 32), ("sel", 4))}
        mtip = Signal(); msip = Signal(); meip = Signal()
        dbg_valid = Signal(); dbg_ready = Signal(); dbg_wr = Signal(); dbg_addr = Signal(8); dbg_rsp = Signal(32)
        dbg_src = Signal(); dbg_wd = Signal(32)          # eb=True: the access is the Etherbone port's (data dbg_wd)
        dbg_data = Mux(dbg_src, dbg_wd, stage) if self.eb else stage
        m.submodules.cpu = Instance(
            self.core,
            i_clk=ClockSignal(), i_reset=core_rst, i_debugReset=ResetSignal(),
            i_externalResetVector=C(RAM_BASE, 32), i_timerInterrupt=mtip, i_softwareInterrupt=msip,
            i_externalInterruptArray=Cat(meip, C(0, 31)),
            o_iBusWishbone_CYC=i["cyc"], o_iBusWishbone_STB=i["stb"], i_iBusWishbone_ACK=i["ack"],
            o_iBusWishbone_ADR=i["adr"], i_iBusWishbone_DAT_MISO=i["dat_r"], i_iBusWishbone_ERR=C(0, 1),
            o_dBusWishbone_CYC=d["cyc"], o_dBusWishbone_STB=d["stb"], i_dBusWishbone_ACK=d["ack"],
            o_dBusWishbone_WE=d["we"], o_dBusWishbone_ADR=d["adr"], i_dBusWishbone_DAT_MISO=d["dat_r"],
            o_dBusWishbone_DAT_MOSI=d["dat_w"], o_dBusWishbone_SEL=d["sel"], i_dBusWishbone_ERR=C(0, 1),
            i_debug_bus_cmd_valid=dbg_valid, o_debug_bus_cmd_ready=dbg_ready, i_debug_bus_cmd_payload_wr=dbg_wr,
            i_debug_bus_cmd_payload_address=dbg_addr, i_debug_bus_cmd_payload_data=dbg_data,
            o_debug_bus_rsp_data=dbg_rsp, o_debug_resetOut=dbg_reset_out, o_halted=self.halted,
        )

        # instruction bus: one wait state (registered BRAM output)
        i_go = i["cyc"] & i["stb"] & ~i["ack"]
        # MAX_FANOUT on the port-A address: on a Kintex-7 at 120 MHz one of the worst paths was the I-cache line loader's
        # address register -> ram ADDR, 0 logic levels, 6.8 ns of route (96 %), fanout 65 (the RAM's RAMB36 columns);
        # synthesis replicates the driving register (inside the VexRiscv netlist) so each copy feeds ~16 RAMB36.
        # Attribute only: clock-identical.
        ia = Signal(aw, name="ibus_ram_addr", attrs={"max_fanout": 16})
        m.d.comb += [ia.eq(i["adr"][:aw]), rd_a.addr.eq(ia), rd_a.en.eq(i_go), i["dat_r"].eq(rd_a.data)]
        m.d.sync += i["ack"].eq(i_go & ~core_rst)

        # data bus: RAM below bit 31, IO above (one wait state; a write into a full FIFO waits)
        d_go = Signal(); d_io = Signal(); io_ack = Signal(); io_rdata = Signal(32); d_ram_ack = Signal(); d_was_io = Signal()
        m.d.comb += [d_go.eq(d["cyc"] & d["stb"] & ~d["ack"] & ~core_rst), d_io.eq(d["adr"][29])]
        b_addr = Mux(run, d["adr"][:aw], ld_addr[:aw])
        b_ren = d_go & ~d_io
        b_wdata = Mux(run, d["dat_w"], stage)
        b_wen = Mux(run, Mux(d_go & ~d_io & d["we"], d["sel"], 0), Mux(ld_we, 0xF, 0))
        if self.eb:
            # Etherbone RAM window (xb_dbg 0): a third requester on port B, in a clock where neither the data bus
            # nor op_load uses it, only while the core is held or halted
            xb_ram = Signal(); eb_go = Signal(); eb_refuse = Signal(); eb_rd_ack = Signal(); eb_dirty = Signal()
            with m.If(self.xb_req & ~self.xb_dbg):
                m.d.sync += xb_ram.eq(1)
            ram_ok = ~run | self.halted
            m.d.comb += [eb_go.eq(xb_ram & ram_ok & ~(d_go & ~d_io) & ~ld_we), eb_refuse.eq(xb_ram & ~ram_ok)]
            with m.If(eb_go | eb_refuse):
                m.d.sync += xb_ram.eq(0)
            m.d.sync += eb_rd_ack.eq(eb_go & ~self.xb_we)
            with m.If(eb_go & self.xb_we & run):        # written under the halted core: flush before it resumes
                m.d.sync += eb_dirty.eq(1)
            b_addr = Mux(eb_go, self.xb_addr[:aw], b_addr)
            b_ren = b_ren | eb_go
            b_wdata = Mux(eb_go, self.xb_wdata, b_wdata)
            b_wen = Mux(eb_go, Mux(self.xb_we, self.xb_sel, 0), b_wen)
        m.d.comb += [rd_b.addr.eq(b_addr), wr_b.addr.eq(rd_b.addr), rd_b.en.eq(b_ren), wr_b.data.eq(b_wdata),
                     wr_b.en.eq(b_wen)]
        m.d.sync += [d_ram_ack.eq(d_go & ~d_io), d_was_io.eq(d_io)]
        m.d.comb += [d["ack"].eq(d_ram_ack | io_ack), d["dat_r"].eq(Mux(d_was_io, io_rdata, rd_b.data))]

        io_go = d_go & d_io
        page = d["adr"][10:14]; widx = d["adr"][0:10]      # 4 KB pages, word index within the page
        wdat = d["dat_w"]; we = d["we"]
        wr = io_go & we; rd = io_go & ~we

        def at(name):
            a = MAP[name]
            return (page == (a >> 12)) & (widx == ((a & 0xFFF) >> 2))

        # ---- SYS ----------------------------------------------------------------------------------------------
        cycle = Signal(32); scratch = Signal(32); irq_prev = Signal(8)
        m.d.sync += cycle.eq(cycle + 1)
        m.d.soc += irq_prev.eq(self.irq)
        with m.If(wr & at("SOC_SYS_SCRATCH")): m.d.soc += scratch.eq(wdat)
        with m.If(wr & at("X_SYS_MSIP")): m.d.soc += msip.eq(wdat[0])
        with m.If(wr & at("X_SYS_GPIO_OUT")): m.d.soc += self.gpio_out.eq(wdat)
        if self.wdt_feed_on:                # a core's watchdog kick: bit k of the write toggles index k (no read needed).
            # `sync`, not `soc`: holding the core (run 0 resets `soc`) must not make an edge, i.e. a feed
            with m.If(wr & at("X_SYS_WDT_FEED")): m.d.sync += self.wdt_feed.eq(self.wdt_feed ^ wdat[0:4])

        # ---- timer: microseconds from the radio's sample strobe (never reset by `run`: stamp == stamps_per_us * us + sub) ----
        us = Signal(32); sub = Signal(range(US_STROBES))
        with m.If(self.now_stb):
            m.d.sync += sub.eq(Mux(sub == US_STROBES - 1, 0, sub + 1))
            with m.If(sub == US_STROBES - 1):
                m.d.sync += us.eq(us + 1)
        lat_sub = Signal(6); lat_now = Signal(24)
        with m.If(rd & at("SOC_TMR_US")):
            m.d.soc += [lat_sub.eq(sub), lat_now.eq(self.now)]
        cmp = Signal(32); cmp_en = Signal()
        with m.If(wr & at("SOC_TMR_CMP")): m.d.soc += cmp.eq(wdat)
        with m.If(wr & at("SOC_TMR_CMP_EN")): m.d.soc += cmp_en.eq(wdat[0])
        diff = Signal(32)
        m.d.comb += diff.eq(us - cmp)
        m.d.soc += mtip.eq(cmp_en & ~diff[31])

        # ---- mailbox ------------------------------------------------------------------------------------------
        m.submodules.txf = txf = DomainRenamer("soc")(SyncFIFOBuffered(width=9, depth=TX_DEPTH))
        spacing = Signal(16, init=SPACING_DEFAULT)
        with m.If(wr & at("X_MBX_TX_SPACING")): m.d.soc += spacing.eq(wdat[0:16])
        m.submodules.rxf = rxf = DomainRenamer("soc")(SyncFIFOBuffered(width=9, depth=RX_DEPTH))
        rx_dropped = Signal(16)
        m.d.comb += [rxf.w_data.eq(hc[0:9]), rxf.w_en.eq(hit(P.op_mailbox) & run)]
        with m.If(hit(P.op_mailbox) & ~(run & rxf.w_rdy)):
            m.d.sync += rx_dropped.eq(rx_dropped + 1)
        tx_wr = wr & (at("SOC_MBX_TX") | at("X_MBX_TX_EOP"))
        m.d.comb += [txf.w_data.eq(Mux(at("X_MBX_TX_EOP"), 0x100, wdat[0:8])), txf.w_en.eq(tx_wr & txf.w_rdy),
                     rxf.r_en.eq(rd & at("SOC_MBX_RX") & rxf.r_rdy)]

        # ---- command port: CPU words into the radio's command bus -------------------------------------------------
        m.submodules.cmdf = cmdf = DomainRenamer("soc")(SyncFIFO(width=32, depth=CMD_DEPTH))
        cmd_wr = wr & at("SOC_CMD")
        m.d.comb += [cmdf.w_data.eq(wdat), cmdf.w_en.eq(cmd_wr & cmdf.w_rdy)]

        # ---- RX captures: one position's frame into a buffer -----------------------------------------------------------
        # The BLE one (SOC_RXC_*, RXC_BUF_LEN bytes, IRQ_RX_*), then one for each of RadioPort.captures (X_CAP_* at CAP_STEP apart)
        def capture(p, rx, n, base, buf_len):
            """rx: (sof, stb, eof, crc, data, rssi) of n positions; base: its CTRL register's offset from IO_BASE. The names are the
            BLE capture's own (p "rxc"), which netlists and proofs have used"""
            def reg(k, name="CTRL"):
                a = base + CAP_REG[name] + 4 * k
                return (page == (a >> 12)) & (widx == ((a & 0xFFF) >> 2))
            sig = lambda name, *a: Signal(*a, name=f"{p}_{name}")
            loc = lambda name, *a: Signal(*a, name=name if p == "rxc" else f"{p}_{name}")
            rxc_en = sig("en"); rxc_slot = sig("slot", 5); rxc_win = sig("win"); rxc_open = sig("open", 24); rxc_close = sig("close", 24)
            with m.If(wr & reg(0)):
                m.d.soc += [rxc_en.eq(wdat[0]), rxc_slot.eq(wdat[8:13]), rxc_win.eq(wdat[16])]
            with m.If(wr & reg(0, "OPEN")): m.d.soc += rxc_open.eq(wdat[0:24])
            with m.If(wr & reg(0, "CLOSE")): m.d.soc += rxc_close.eq(wdat[0:24])
            # the selected position's signals, registered (one clock behind the receiver; stamps taken here too)
            s_sof = loc("s_sof"); s_stb = loc("s_stb"); s_eof = loc("s_eof"); s_crc = loc("s_crc"); s_data = loc("s_data", 8); s_rssi = loc("s_rssi", 16)
            sel = rxc_slot
            m.d.sync += [x.eq(Array(y)[sel] if n else 0) for x, y in zip((s_sof, s_stb, s_eof, s_crc, s_data, s_rssi), rx)]
            IDLE, ARMED, RECV, DONE = 0, 1, 2, 3
            rxc_state = sig("state", 2); rxc_crc = sig("crc"); rxc_wfr = sig("wfr"); rxc_cnt = sig("cnt", 9); rxc_drop = sig("drop", 16)
            rxc_sof_t = sig("sof_t", 24); rxc_eof_t = sig("eof_t", 24); rxc_rssi = sig("rssi", 16)
            set_hdr = loc("set_hdr"); set_end = loc("set_end"); set_wfr = loc("set_wfr")
            rxbuf = memory.Memory(shape=32, depth=(buf_len + 3) // 4, init=[])
            m.submodules["rxbuf" if p == "rxc" else p + "_buf"] = rxbuf
            bw = rxbuf.write_port(granularity=8); br = rxbuf.read_port()
            m.d.comb += [bw.addr.eq(rxc_cnt[2:]), bw.data.eq(Cat(s_data, s_data, s_data, s_data))]
            now_d = loc("now_d", 24)                  # `now` aligned with the registered receiver signals
            m.d.sync += now_d.eq(self.now)
            in_win = loc("in_win")
            m.d.comb += in_win.eq(((now_d - rxc_open)[:24] < (rxc_close - rxc_open)[:24]))
            arm = wr & reg(0, "ARM")
            with m.If(arm & wdat[1]):
                m.d.soc += rxc_state.eq(IDLE)
            with m.Elif(arm & wdat[0]):
                m.d.soc += [rxc_state.eq(ARMED), rxc_cnt.eq(0), rxc_crc.eq(0), rxc_wfr.eq(0)]
            with m.Elif(rxc_en):
                with m.Switch(rxc_state):
                    with m.Case(ARMED):
                        with m.If(s_sof & (~rxc_win | in_win)):
                            m.d.soc += [rxc_state.eq(RECV), rxc_sof_t.eq(now_d), rxc_rssi.eq(s_rssi), rxc_cnt.eq(0)]
                        with m.Elif(rxc_win & (now_d == rxc_close)):
                            m.d.soc += [rxc_state.eq(DONE), rxc_wfr.eq(1)]
                            m.d.comb += set_wfr.eq(1)
                        with m.If(s_eof):
                            m.d.soc += rxc_drop.eq(rxc_drop + 1)
                    with m.Case(RECV):
                        with m.If(s_stb & (rxc_cnt < buf_len)):
                            m.d.comb += bw.en.eq(1 << rxc_cnt[:2])
                            m.d.soc += rxc_cnt.eq(rxc_cnt + 1)
                            m.d.comb += set_hdr.eq(rxc_cnt == 1)
                        with m.If(s_eof):
                            m.d.soc += [rxc_state.eq(DONE), rxc_crc.eq(s_crc), rxc_eof_t.eq(now_d)]
                            m.d.comb += set_end.eq(1)
                    with m.Default():
                        with m.If(s_eof):
                            m.d.soc += rxc_drop.eq(rxc_drop + 1)
            b0 = base + CAP_REG["BUF"]
            w0 = (b0 & 0xFFF) >> 2
            buf_rd = rd & (page == (b0 >> 12)) & (widx >= w0)
            if p != "rxc":                        # the BLE capture's buffer has the rest of its page; these have neighbours
                buf_rd = buf_rd & (widx < w0 + rxbuf.depth)
            m.d.comb += br.addr.eq(widx - w0)
            was_buf = loc("was_buf")
            return dict(set=(set_hdr, set_end, set_wfr), buf_rd=buf_rd, was_buf=was_buf, data=br.data, done=rxc_en & (rxc_state == DONE),
                        read={"CTRL": Cat(rxc_en, C(0, 7), rxc_slot, C(0, 3), rxc_win), "OPEN": rxc_open, "CLOSE": rxc_close,
                              "STATUS": Cat(rxc_state, C(0, 1), rxc_cnt[8], rxc_crc, rxc_wfr, C(0, 2), rxc_cnt[:8], rxc_drop),
                              "SOF": rxc_sof_t, "EOF": rxc_eof_t, "RSSI": rxc_rssi})

        rxc = capture("rxc", (self.rx_sof, self.rx_stb, self.rx_eof, self.rx_crc, self.rx_data, self.rx_rssi), P.ble_positions,
                      MAP["SOC_RXC_CTRL"], RXC_BUF_LEN)
        set_hdr, set_end, set_wfr = rxc["set"]; buf_rd = rxc["buf_rd"]; was_buf = rxc["was_buf"]; br_data = rxc["data"]
        caps = []                                 # RadioPort.captures: (port, its capture, its CTRL offset)
        for k, c in enumerate(P.captures):
            x = self.captures[c.name]
            base = MAP["X_CAP_CTRL"] + CAP_STEP * k
            caps.append((c, capture("cap_" + c.name, (x.sof, x.stb, x.eof, x.crc, x.data, x.rssi), c.positions, base, c.buf_len), base))

        # ---- TX results: src_ble_result TIME (kind 3) + result (kind 2) pairs -> FIFO ------------------------------
        m.submodules.txr = txr = DomainRenamer("soc")(SyncFIFO(width=40, depth=TXR_DEPTH))
        txr_t = Signal(24); txr_t_pop = Signal(24)
        ll_src = self.ll_word[26:32] == P.src_ble_result; ll_kind = self.ll_word[24:26]
        with m.If(self.ll_stb & ll_src & (ll_kind == 3)):
            m.d.soc += txr_t.eq(self.ll_word[0:24])
        m.d.comb += [txr.w_data.eq(Cat(self.ll_word[8:24], txr_t)),
                     txr.w_en.eq(self.ll_stb & ll_src & (ll_kind == 2))]
        txr_pop = rd & at("SOC_TXR_POP")
        m.d.comb += txr.r_en.eq(txr_pop & txr.r_rdy)
        with m.If(txr_pop & txr.r_rdy):
            m.d.soc += txr_t_pop.eq(txr.r_data[16:40])

        # ---- AES-128 (encrypt only; aes.py): 16 word registers on page 7, no wait states --------------------------------
        was_ccm = Signal()
        if self.aes == "aesccm":                 # AesCcm: the whole page; its rdata is valid the clock after re
            from amaranth_ble.ccm import AesCcm
            m.submodules.aes = aes = DomainRenamer("soc")(AesCcm())
            ccm_sel = page == AES_PAGE
            aes_sel = C(0, 1)
            m.d.comb += [aes.addr.eq(widx), aes.wdata.eq(wdat), aes.we.eq(wr & ccm_sel), aes.re.eq(rd & ccm_sel)]
            m.d.sync += was_ccm.eq(rd & ccm_sel)
        else:
            from .aes import Aes128
            m.submodules.aes = aes = DomainRenamer("soc")(Aes128())
            aes_sel = (page == AES_PAGE) & (widx < 16)
            m.d.comb += [aes.addr.eq(widx[0:4]), aes.wdata.eq(wdat), aes.we.eq(wr & aes_sel)]

        # ---- RNG: ring-oscillator TRNG -> von Neumann bits -> bytes in a FIFO (SOC_RNG pops); raw 32-bit
        # words in a second FIFO (SOC_RNG_RAW pops, the measurement path); health flags + bias meter in SOC_RNG_STAT.
        # SOC_RNG_STAT write: [0] clear the sticky health flags, [1] rings enabled (default 1), [2] raw mode (SOC_RNG
        # bytes are raw bits instead of debiased ones; for measurement). The input samples' LSBs are not mixed in:
        # the stream must be measurable as the rings alone (an RF-exposed source could be biased from outside).
        # SOC_RNG_DEC resets to 6 (one raw bit per 64 clocks: the first setting whose raw bits passed SP 800-90B's IID tests, on
        # a Kintex-7); SOC_RNG_SETTLE (raw-bit instants discarded after each enable) resets
        # to 128, which is >= 1 us of settle at any decimation (dec 0: the start state stayed visible for 725 ns).
        trng_en = Signal(init=1); trng_raw_mode = Signal(); trng_clear = Signal()
        trng_dec = Signal(4, init=TRNG_DEC_RESET); trng_settle = Signal(12, init=TRNG_SETTLE_RESET); trng_settling = Signal()
        # SOC_RNG_MASK: [7:0] per-ring enables, [10:8] frequency-counter ring, [11] counter on, [15:12] window log2 - 10;
        # SOC_RNG_FREQ: [23:0] (ring / 32) rising edges in the last window, [31] valid
        trng_mask = Signal(16, init=iface.REG["RNG_MASK"].reset); t_freq = Signal(24); t_freq_valid = Signal()
        t_raw_bit = Signal(); t_raw_stb = Signal(); t_raw_word = Signal(32); t_raw_word_stb = Signal()
        t_vn_bit = Signal(); t_vn_stb = Signal(); rct_fail = Signal(); apt_fail = Signal(); ones_last = Signal(16)
        if self.trng_module:
            m.submodules.trng = Instance(
                self.trng_module, i_clk=ClockSignal(), i_rst=ResetSignal(), i_en=trng_en & run,  # rings stopped while the CPU is held
                i_dec=trng_dec, i_settle=trng_settle,
                i_clear=trng_clear, o_settling=trng_settling, i_mask=trng_mask[0:8], i_fsel=trng_mask[8:11],
                i_fen=trng_mask[11], i_fwin=trng_mask[12:16], o_freq_count=t_freq, o_freq_valid=t_freq_valid,
                o_raw_bit=t_raw_bit, o_raw_stb=t_raw_stb, o_raw_word=t_raw_word, o_raw_word_stb=t_raw_word_stb,
                o_vn_bit=t_vn_bit, o_vn_stb=t_vn_stb, o_rct_fail=rct_fail, o_apt_fail=apt_fail, o_ones_last=ones_last)
        else:
            from amaranth_crypto.trng import RingOscTrng, xilinx_ring, model_ring
            m.submodules.trng = t = RingOscTrng(ring=xilinx_ring if self.trng == "xilinx" else model_ring())
            m.d.comb += [t.en.eq(trng_en & run), t.dec.eq(trng_dec), t.settle.eq(trng_settle), t.clear.eq(trng_clear),
                         trng_settling.eq(t.settling), t.mask.eq(trng_mask[0:8]), t.fsel.eq(trng_mask[8:11]),
                         t.fen.eq(trng_mask[11]), t.fwin.eq(trng_mask[12:16]), t_freq.eq(t.freq_count),
                         t_freq_valid.eq(t.freq_valid), t_raw_bit.eq(t.raw_bit), t_raw_stb.eq(t.raw_stb),
                         t_raw_word.eq(t.raw_word), t_raw_word_stb.eq(t.raw_word_stb), t_vn_bit.eq(t.vn_bit),
                         t_vn_stb.eq(t.vn_stb), rct_fail.eq(t.rct_fail), apt_fail.eq(t.apt_fail),
                         ones_last.eq(t.ones_last)]
        m.submodules.rngf = rngf = DomainRenamer("soc")(SyncFIFOBuffered(width=8, depth=RNG_DEPTH))
        m.submodules.rawf = rawf = DomainRenamer("soc")(SyncFIFOBuffered(width=32, depth=RAW_DEPTH))
        rng_sh = Signal(8); rng_n = Signal(3); raw_dropped = Signal(8)
        rng_level = Signal(8)                    # rngf.level is 7 bits for depth 64: widen, or STAT's fields shift
        m.d.comb += rng_level.eq(rngf.level)
        bit_stb = Mux(trng_raw_mode, t_raw_stb, t_vn_stb); bit_val = Mux(trng_raw_mode, t_raw_bit, t_vn_bit)
        m.d.comb += [rngf.w_data.eq(Cat(bit_val, rng_sh[0:7])), rngf.w_en.eq(bit_stb & (rng_n == 7)),
                     rawf.w_data.eq(t_raw_word), rawf.w_en.eq(t_raw_word_stb)]
        with m.If(bit_stb):
            m.d.soc += [rng_sh.eq(Cat(bit_val, rng_sh[0:7])), rng_n.eq(rng_n + 1)]
        with m.If(t_raw_word_stb & ~rawf.w_rdy & (raw_dropped != 0xFF)):
            m.d.soc += raw_dropped.eq(raw_dropped + 1)          # SOC_RNG_STAT[5]: a raw word was lost since the last write
        m.d.comb += [rngf.r_en.eq(rd & at("SOC_RNG") & rngf.r_rdy), rawf.r_en.eq(rd & at("SOC_RNG_RAW") & rawf.r_rdy)]
        m.d.comb += trng_clear.eq(wr & at("SOC_RNG_STAT") & wdat[0])
        with m.If(wr & at("SOC_RNG_STAT")):
            m.d.soc += [trng_en.eq(wdat[1]), trng_raw_mode.eq(wdat[2]), raw_dropped.eq(0)]
        with m.If(wr & at("SOC_RNG_DEC")):
            m.d.soc += trng_dec.eq(wdat[0:4])                  # log2 raw-bit decimation
        with m.If(wr & at("SOC_RNG_SETTLE")):
            m.d.soc += trng_settle.eq(wdat[0:12])              # raw-bit instants discarded after each enable
        with m.If(wr & at("SOC_RNG_MASK")):
            m.d.soc += trng_mask.eq(wdat[0:16])

        # ---- OT RCP read paths (otrcp=True; otrcp_regs.py): IO page 9 --------------------------------------------
        otr = self._otrcp(m, rd, wr, wdat, page, widx, run, hit) if self.otrcp else None

        # ---- interrupt controller ------------------------------------------------------------------------------
        nirq = 23 if caps else 22 if self.otrcp else 16           # otrcp: bits 16-21 (otrcp_regs.X_IRQ_*); captures: bit 22
        latched = Signal(nirq); irq_en = Signal(nirq)
        ack = Mux(wr & at("SOC_IRQ_ACK"), wdat[0:nirq], 0)
        rise = self.irq & ~irq_prev
        if self.otrcp:
            m.d.soc += latched.eq((latched & ~ack) | Cat(set_hdr, set_end, set_wfr, C(0, 5), rise, C(0, 4),
                                                         otr["lo_irq"], otr["lapse_irq"]))
        else:
            m.d.soc += latched.eq((latched & ~ack) | Cat(set_hdr, set_end, set_wfr, C(0, 5), rise))
        with m.If(wr & at("SOC_IRQ_EN")): m.d.soc += irq_en.eq(wdat[0:nirq])
        pend = Signal(nirq)
        levels = Cat(C(0, 3), txr.r_rdy, rxf.r_rdy, txf.level < TX_DEPTH // 2,
                     cmdf.level == 0, self.xio_irq if self.net else C(0, 1), C(0, 8))
        if self.otrcp:
            levels = Cat(levels, otr["irq_level"], C(0, 2))
        if caps:
            cap_done = Signal()
            m.d.comb += cap_done.eq(Cat(*(x["done"] for _c, x, _b in caps)).any())
            levels = Cat(levels, C(0, 22 - len(levels)), cap_done)
        m.d.comb += pend.eq(latched | levels)
        m.d.soc += meip.eq((pend & irq_en).any())

        # ---- IO stall and read data ---------------------------------------------------------------------------
        stall = (tx_wr & ~txf.w_rdy) | (cmd_wr & ~cmdf.w_rdy)
        if self.otrcp:
            stall = stall | otr["stall"]
        was_xio = Signal()
        if self.net:                             # external IO page: the network block's registers
            xsel = page == NET_PAGE
            stall = stall | (wr & xsel & self.xio_stall)
            m.d.comb += [self.xio_addr.eq(widx), self.xio_wdata.eq(wdat), self.xio_we.eq(wr & xsel & ~self.xio_stall),
                         self.xio_re.eq(rd & xsel)]
            m.d.sync += was_xio.eq(rd & xsel)
        m.d.sync += [io_ack.eq(io_go & ~stall), was_buf.eq(buf_rd)]
        m.d.sync += [x["was_buf"].eq(x["buf_rd"]) for _c, x, _b in caps]
        rdata = Signal(32)
        with m.If(rd):
            with m.Switch(Cat(widx, page)):
                def case(name, value):
                    a = MAP[name]
                    with m.Case(((a & 0xFFF) >> 2) | ((a >> 12) << 10)):
                        m.d.sync += rdata.eq(value)
                case("SOC_IRQ_PEND", pend); case("SOC_IRQ_EN", irq_en); case("SOC_SYS_ID", SOC_ID)
                case("SOC_SYS_SCRATCH", scratch); case("X_SYS_CYCLE", cycle); case("X_SYS_RAMSIZE", 4 * self.ram_words)
                case("X_SYS_MSIP", msip); case("X_SYS_STATUS", self.status); case("X_SYS_GPIO_OUT", self.gpio_out)
                case("X_SYS_NOW", self.now)
                if self.wdt_feed_on:
                    case("X_SYS_WDT_FEED", Cat(self.wdt_feed, C(0, 4), C(1, 1)))
                case("SOC_TMR_US", us); case("SOC_TMR_SUB", lat_sub); case("SOC_TMR_NOW", lat_now)
                case("SOC_TMR_CMP", cmp); case("SOC_TMR_CMP_EN", cmp_en)
                case("SOC_MBX_RX", Cat(rxf.r_data[0:8], rxf.r_rdy, rxf.r_data[8]))
                case("SOC_MBX_RX_LEVEL", rxf.level); case("SOC_MBX_TX_SPACE", TX_DEPTH - txf.level)
                case("X_MBX_TX_SPACING", spacing); case("X_MBX_RX_DROPPED", rx_dropped)
                case("SOC_CMD_SPACE", CMD_DEPTH - cmdf.level)
                for name in ("CTRL", "OPEN", "CLOSE", "STATUS", "SOF", "EOF", "RSSI"): case("SOC_RXC_" + name, rxc["read"][name])
                if caps: case("X_SYS_CAPTURES", len(caps))
                for c, x, base in caps:
                    for name, value in (x["read"] | {"INFO": c.positions | c.buf_len << 8 | CAPTURE_KINDS.index(c.kind) << 24}).items():
                        a = base + CAP_REG[name]
                        with m.Case(((a & 0xFFF) >> 2) | ((a >> 12) << 10)):
                            m.d.sync += rdata.eq(value)
                case("SOC_TXR_POP", Cat(C(0, 8), txr.r_data[0:16], C(0, 7), txr.r_rdy))
                case("SOC_TXR_T", txr_t_pop)
                case("SOC_RNG", Cat(rngf.r_data, C(0, 23), rngf.r_rdy))
                case("SOC_RNG_STAT", Cat(rct_fail, apt_fail, trng_en, trng_raw_mode, rawf.r_rdy, raw_dropped != 0,
                                        trng_settling, C(0, 1),
                                        rng_level, ones_last))
                case("SOC_RNG_RAW", rawf.r_data)
                case("SOC_RNG_DEC", trng_dec); case("SOC_RNG_SETTLE", trng_settle); case("SOC_RNG_MASK", trng_mask)
                case("SOC_RNG_FREQ", Cat(t_freq, C(0, 7), t_freq_valid))
                if self.otrcp:
                    for a, value in otr["cases"]:
                        with m.Case(((a & 0xFFF) >> 2) | ((a >> 12) << 10)):
                            m.d.sync += rdata.eq(value)
                with m.Default():
                    m.d.sync += rdata.eq(0)
            with m.If(aes_sel):
                m.d.sync += rdata.eq(aes.rdata)
        if self.aes == "aesccm":
            rdata_x = Mux(was_ccm, aes.rdata, rdata)
        else:
            rdata_x = rdata
        if self.otrcp:                           # page 9's frame buffer window (registered read port, like RXC_BUF)
            was_obuf = Signal()
            m.d.sync += was_obuf.eq(otr["buf_rd"])
            rdata_x = Mux(was_obuf, otr["buf_data"], rdata_x)
        if self.net:
            rdata_x = Mux(was_xio, self.xio_rdata, rdata_x)
        for _c, x, _b in caps:
            rdata_x = Mux(x["was_buf"], x["data"], rdata_x)
        m.d.comb += io_rdata.eq(Mux(was_buf, br_data, rdata_x))
        # SOC_TXR_POP [23:8] = the result word's payload [23:8] (status, seq), as regs.h has it

        # RXC_STATUS [15:8] is the byte count's low 8 bits as regs.h has it; [3] (unused there) is its bit 8, since
        # the buffer holds up to 264 bytes

        # ---- packet words to the host: debug/report first, then mailbox bytes, at most one per `spacing` clocks -----------
        # mailbox byte counters (16 bits, wrapping): report indices 3-6
        mb_rx_in = Signal(16); mb_rx_rd = Signal(16); mb_tx_in = Signal(16); mb_tx_out = Signal(16)
        with m.If(rxf.w_en & rxf.w_rdy):
            m.d.sync += mb_rx_in.eq(mb_rx_in + 1)
        with m.If(rxf.r_en):
            m.d.sync += mb_rx_rd.eq(mb_rx_rd + 1)
        with m.If(txf.w_en):
            m.d.sync += mb_tx_in.eq(mb_tx_in + 1)
        with m.If(txf.r_en):
            m.d.sync += mb_tx_out.eq(mb_tx_out + 1)
        rep = Signal(3)
        rep_vals = Array([Cat(run, self.halted, ~txf.r_rdy, cmdf.level != 0, C(0, 12)), rxf.level[:16], rx_dropped,
                          mb_rx_in, mb_rx_rd, mb_tx_in, mb_tx_out])
        N_REP = len(rep_vals)
        dbg_pend = Signal(2); dbg_lat = Signal(32)
        gap = Signal(16); cnt = Signal(16)
        m.d.sync += gap.eq(Mux(gap == 0, 0, gap - 1))
        with m.If(rep_req):
            m.d.sync += rep.eq(N_REP)
        word = Signal(32); valid = Signal()
        m.d.comb += [self.word.eq(word), self.valid.eq(valid)]
        with m.If(valid & self.ready):
            m.d.sync += [valid.eq(0), gap.eq(spacing)]
        with m.Elif(~valid & (gap == 0)):
            with m.If(dbg_pend != 0):
                hi = dbg_pend == 1
                m.d.sync += [valid.eq(1), dbg_pend.eq(dbg_pend - 1),
                             word.eq(Cat(Mux(hi, dbg_lat[16:32], dbg_lat[0:16]), C(0, 4),
                                         Mux(hi, C(REP_DBG_HI, 4), C(REP_DBG_LO, 4)), C(KIND_REPORT, 2), C(SRC_SOC, 6)))]
            with m.Elif(rep != 0):
                idx = Signal(3)
                m.d.comb += idx.eq(N_REP - rep)
                m.d.sync += [valid.eq(1), rep.eq(rep - 1),
                             word.eq(Cat(rep_vals[idx], idx, C(0, 1), C(REP_STATUS, 4), C(KIND_REPORT, 2), C(SRC_SOC, 6)))]
            with m.Elif(txf.r_rdy & ~(otr["stxf"].r_rdy & otr["turn46"]) if self.otrcp else txf.r_rdy):
                if self.otrcp:                    # HCI and Spinel bytes take turns word by word
                    m.d.sync += otr["turn46"].eq(1)
                m.d.comb += txf.r_en.eq(1)
                with m.If(txf.r_data[8]):
                    m.d.sync += word.eq(Cat(cnt, C(0, 8), C(KIND_EOP, 2), C(SRC_SOC, 6)))
                    m.d.soc += cnt.eq(0)
                with m.Else():
                    m.d.sync += word.eq(Cat(txf.r_data[0:8], C(0, 16), C(KIND_DATA, 2), C(SRC_SOC, 6)))
                    m.d.soc += cnt.eq(cnt + 1)
                m.d.sync += valid.eq(1)
            if self.otrcp:                        # src_rcp_mailbox: Spinel mailbox bytes (kind 1) and EOP counts (kind 2)
                stxf, cnt2 = otr["stxf"], otr["cnt46"]
                with m.Elif(stxf.r_rdy):
                    m.d.comb += stxf.r_en.eq(1)
                    m.d.sync += [otr["turn46"].eq(0), valid.eq(1)]
                    with m.If(stxf.r_data[8]):
                        m.d.sync += word.eq(Cat(cnt2, C(0, 8), C(KIND_EOP, 2), C(otr["src"], 6)))
                        m.d.soc += cnt2.eq(0)
                    with m.Else():
                        m.d.sync += word.eq(Cat(stxf.r_data[0:8], C(0, 16), C(KIND_DATA, 2), C(otr["src"], 6)))
                        m.d.soc += cnt2.eq(cnt2 + 1)

        # ---- debug bus: one access per op_debug, answered with the response (two kind-3 words) -------------------
        dbg_busy = Signal(); rsp_wait = Signal()
        m.d.comb += dbg_valid.eq(dbg_busy)
        with m.If(hit(P.op_debug) & ~dbg_busy):
            m.d.sync += [dbg_busy.eq(1), dbg_wr.eq(hc[8]), dbg_addr.eq(hc[0:8])]
            if self.eb:
                m.d.sync += dbg_src.eq(0)
        with m.If(dbg_busy & dbg_ready):
            m.d.sync += [dbg_busy.eq(0), rsp_wait.eq(1)]
        with m.If(rsp_wait & ~dbg_src if self.eb else rsp_wait):   # rsp_data is valid the clock after the accepted command
            m.d.sync += [rsp_wait.eq(0), dbg_lat.eq(dbg_rsp), dbg_pend.eq(2)]
        if self.eb:
            self._eb_debug(m, run, hit, dbg_busy, dbg_ready, rsp_wait, dbg_src, dbg_wd, dbg_wr, dbg_addr, dbg_rsp,
                           eb_dirty, eb_go, eb_refuse, eb_rd_ack, rd_b.data)
            m.d.sync += self.mbx_room.eq(~run | (rxf.level <= RX_DEPTH - MBX_SLACK))

        # ---- command merge (CmdMerge): host commands first, through a short FIFO when the bus is busy; the CPU's
        # fill the gaps; 3 free clocks after every exclusive word. host_ready is the back-pressure to the host's side.
        m.submodules.merge = merge = CmdMerge(P, tag=self.otrcp)
        m.d.comb += [merge.host_cmd.eq(hc), merge.host_stb.eq(hs),
                     merge.cpu_cmd.eq(cmdf.r_data), merge.cpu_rdy.eq(cmdf.r_rdy), cmdf.r_en.eq(merge.cpu_take),
                     self.cmd_out.eq(merge.out),
                     # otrcp: the owner rule and the host-word guard drop words here
                     self.cmd_out_stb.eq(merge.out_stb & ~otr["gate"](merge.out, merge.out_stb, merge.out_cpu)
                                         if self.otrcp else merge.out_stb),
                     self.host_ready.eq(merge.host_ready), self.host_lost.eq(merge.host_lost)]
        return m

    def _eb_debug(self, m, run, hit, dbg_busy, dbg_ready, rsp_wait, dbg_src, dbg_wd, dbg_wr, dbg_addr, dbg_rsp,
                  eb_dirty, eb_go, eb_refuse, eb_rd_ack, ram_rdata):
        """eb=True: the Etherbone port's debug-bus accesses (xb_dbg 1) beside op_debug's (which keep priority), the
        flush-on-resume sequence, and the port's answers (RAM ones from the caller's port-B logic)."""
        xb_dbg_p = Signal(); ack = Signal(); err = Signal(); rdata = Signal(32)
        with m.If(self.xb_req & self.xb_dbg):
            m.d.sync += xb_dbg_p.eq(1)
        idle = ~dbg_busy & ~rsp_wait & ~hit(self.radio.op_debug)
        resume = self.xb_we & (self.xb_addr[0:8] == 0) & (self.xb_wdata[25] | self.xb_wdata[4])
        fl_k = Signal(range(len(FLUSH_OPS) + 1)); tmo = Signal(range(DBG_TIMEOUT + 1))
        ops = Array(C(o, 32) for o in FLUSH_OPS)
        with m.If(~run | ~self.halted):          # held: the reset flushes both caches; running: nothing to flush now
            m.d.sync += eb_dirty.eq(0)

        def issue(wr, addr, data):
            m.d.sync += [dbg_busy.eq(1), dbg_src.eq(1), dbg_wr.eq(wr), dbg_addr.eq(addr), dbg_wd.eq(data), tmo.eq(0)]

        def waiting(nxt_ok):
            """In a *W state: the access was taken (response now) or timed out."""
            m.d.sync += tmo.eq(tmo + 1)
            with m.If(rsp_wait):
                m.d.sync += rsp_wait.eq(0)
                nxt_ok()
            with m.Elif(dbg_busy & ~dbg_ready & (tmo == DBG_TIMEOUT)):
                m.d.sync += [dbg_busy.eq(0), xb_dbg_p.eq(0)]
                m.d.comb += err.eq(1)
                m.next = "IDLE"

        with m.FSM(domain="sync"):
            with m.State("IDLE"):
                with m.If(xb_dbg_p & idle):
                    with m.If(eb_dirty & self.halted & resume):
                        m.d.sync += fl_k.eq(0)
                        m.next = "FL_INJ"
                    with m.Else():
                        issue(self.xb_we, self.xb_addr[0:8], self.xb_wdata)
                        m.next = "EB_W"
            with m.State("EB_W"):
                def answer():
                    m.d.sync += xb_dbg_p.eq(0)
                    m.d.comb += [ack.eq(1), rdata.eq(dbg_rsp)]
                    m.next = "IDLE"
                waiting(answer)
            with m.State("FL_INJ"):                       # inject FLUSH_OPS[fl_k] (debug address 4)
                with m.If(idle):
                    issue(1, 4, ops[fl_k])
                    m.next = "FL_INJ_W"
            with m.State("FL_INJ_W"):
                waiting(lambda: setattr(m, "next", "FL_POLL"))
            with m.State("FL_POLL"):                      # read address 0 until the pipeline is not busy ([2])
                with m.If(idle):
                    issue(0, 0, 0)
                    m.next = "FL_POLL_W"
            with m.State("FL_POLL_W"):
                def polled():
                    with m.If(~dbg_rsp[2]):
                        with m.If(fl_k == len(FLUSH_OPS) - 1):
                            m.d.sync += tmo.eq(0)
                            m.next = "FL_SETTLE"
                        with m.Else():
                            m.d.sync += fl_k.eq(fl_k + 1)
                            m.next = "FL_INJ"
                    with m.Else():
                        m.next = "FL_POLL"
                waiting(polled)
            with m.State("FL_SETTLE"):
                m.d.sync += tmo.eq(tmo + 1)
                with m.If(tmo == FLUSH_SETTLE):
                    m.d.sync += eb_dirty.eq(0)
                    m.next = "IDLE"                       # the resume itself goes out from IDLE, now clean
        m.d.comb += [self.xb_ack.eq(ack | (eb_go & self.xb_we) | eb_rd_ack), self.xb_err.eq(err | eb_refuse),
                     self.xb_rdata.eq(Mux(eb_rd_ack, ram_rdata, rdata))]

    def _otrcp(self, m, rd, wr, wdat, page, widx, run, hit):
        """Soc(otrcp=True): IO page 9 (numbers in otrcp_regs.py). Returns a dict the
        caller wires: irq_level (bits 16-19), lo_irq / lapse_irq (latched sets for 20 / 21), stall, cases [(offset,
        value)] for the read mux, buf_rd / buf_data (the frame window), stxf / cnt46 / turn46 / src (src_rcp_mailbox words),
        gate(word, stb, from_cpu) -> refuse (the owner rule and the host-word guard on the merged command bus)."""
        from . import otrcp_regs as R
        P = self.radio
        nz, US_STROBES, CLK_DIV = P.zigbee_slots, P.stamps_per_us, P.clocks_per_us

        def at(name):
            a = R.MAP[name]
            return (page == (a >> 12)) & (widx == ((a & 0xFFF) >> 2))
        cases = []

        def case(name, value):
            cases.append((R.MAP[name], value))

        ctrl = Signal(2)                                   # [0] RCP active (guard), [1] events on
        with m.If(wr & at("X_OTR_CTRL")):
            m.d.soc += ctrl.eq(wdat[0:2])
        guard_on, ev_on = ctrl[0], ctrl[1]
        case("X_OTR_ID", C(R.OTR_ID_VALUE, 32)); case("X_OTR_CAPS", C(R.caps_value(nz, self.zthread), 32))
        case("X_OTR_CTRL", ctrl)

        # ---- free-running radio clock: this clock / clocks_per_us, 64 bits, outside the run reset -------------------------------
        div = Signal(range(CLK_DIV)); clk = Signal(64)
        m.d.sync += div.eq(Mux(div == CLK_DIV - 1, 0, div + 1))
        with m.If(div == CLK_DIV - 1):
            m.d.sync += clk.eq(clk + 1)
        idle = Signal(R.CLK_RUNNING_LOG2, init=(1 << R.CLK_RUNNING_LOG2) - 1)
        with m.If(self.now_stb):
            m.d.sync += idle.eq(0)
        with m.Elif(idle != (1 << R.CLK_RUNNING_LOG2) - 1):
            m.d.sync += idle.eq(idle + 1)
        clk_hi = Signal(32); clk_now = Signal(32)
        with m.If(rd & at("X_OTR_CLK_LO")):
            m.d.soc += [clk_hi.eq(clk[32:64]), clk_now.eq(Cat(self.now, C(0, 7), idle != (1 << R.CLK_RUNNING_LOG2) - 1))]
        case("X_OTR_CLK_LO", clk[0:32]); case("X_OTR_CLK_HI", clk_hi); case("X_OTR_CLK_NOW", clk_now)

        # ---- 802.15.4 RX capture: the selected slot, every frame, into a 16 x 128-byte ring -------------------------
        rx_en = Signal(); rx_slot = Signal(4); keep_bad = Signal()
        ctl_wr = wr & at("X_OTR_RX_CTRL")
        with m.If(ctl_wr):
            m.d.soc += [rx_en.eq(wdat[0]), rx_slot.eq(wdat[8:12]), keep_bad.eq(wdat[16])]
        case("X_OTR_RX_CTRL", Cat(rx_en, C(0, 7), rx_slot, C(0, 4), keep_bad))
        pad = lambda sigs, w: Array(list(sigs) + [C(0, w)] * (16 - len(sigs)))
        t_sof = Signal(); t_stb = Signal(); t_eof = Signal(); t_crc = Signal(); t_ar = Signal(); t_data = Signal(8)
        t_rssi = Signal(8); t_cap = Signal(); t_txa = Signal(); now_d = Signal(24)
        m.d.sync += [t_sof.eq(pad(self.z_sof, 1)[rx_slot]), t_stb.eq(pad(self.z_stb, 1)[rx_slot]),
                     t_eof.eq(pad(self.z_eof, 1)[rx_slot]), t_crc.eq(pad(self.z_crc, 1)[rx_slot]),
                     t_ar.eq(pad(self.z_ar, 1)[rx_slot]), t_data.eq(pad(self.z_data, 8)[rx_slot]),
                     t_rssi.eq(pad(self.z_rssi, 8)[rx_slot]),
                     t_cap.eq(self.z_ack_cap & (self.z_ack_slot == rx_slot)), t_txa.eq(self.tx_active),
                     now_d.eq(self.now)]
        # the microsecond timer (SOC_TMR_US) aligned with the taps: the caller's `us` / `sub` are locals of elaborate,
        # so a copy counts here from the same strobe (never reset by run, identical values)
        us = Signal(32); sub = Signal(range(US_STROBES))
        with m.If(self.now_stb):
            m.d.sync += sub.eq(Mux(sub == US_STROBES - 1, 0, sub + 1))
            with m.If(sub == US_STROBES - 1):
                m.d.sync += us.eq(us + 1)
        us_d = Signal(32); sub_d = Signal(6)
        m.d.sync += [us_d.eq(us), sub_d.eq(sub)]
        #            len 7, fcs 1, rssi 8, ar 1, acked 1, fp 1, own 1, slot 4, sub 6, sof 24, us 32
        DW = 7 + 1 + 8 + 4 + 4 + 6 + 24 + 32
        m.submodules.otr_desc = desc = DomainRenamer("soc")(SyncFIFO(width=DW, depth=R.RING_FRAMES))
        m.submodules.otr_ring = ring = memory.Memory(shape=32, depth=R.RING_FRAMES * R.FRAME_BYTES // 4, init=[])
        rw = ring.write_port(granularity=8); rr = ring.read_port()
        wslot = Signal(4); rslot = Signal(4); cnt = Signal(8); dropped = Signal(16)
        f_rssi = Signal(8); f_ar = Signal(); f_crc = Signal(); f_acked = Signal(); f_own = Signal(); f_slot = Signal(4)
        f_sub = Signal(6); f_sof = Signal(24); f_us = Signal(32); fin = Signal(range(R.DESC_DELAY + 1))
        m.d.comb += [rw.addr.eq(Cat(cnt[2:7], wslot)), rw.data.eq(Cat(t_data, t_data, t_data, t_data))]
        m.d.comb += desc.w_data.eq(Cat(cnt[0:7], f_crc, f_rssi, f_ar, f_acked, f_acked & self.z_ack_fp, f_own, f_slot,
                                       f_sub, f_sof, f_us))
        with m.FSM(domain="soc", name="otr_rx"):
            with m.State("IDLE"):
                with m.If(t_sof & rx_en & ~ctl_wr):
                    with m.If(desc.w_rdy):
                        m.d.soc += [cnt.eq(0), f_rssi.eq(t_rssi), f_acked.eq(0), f_own.eq(t_txa), f_slot.eq(rx_slot),
                                    f_sub.eq(sub_d), f_sof.eq(now_d), f_us.eq(us_d)]
                        m.next = "RECV"
                    with m.Else():
                        m.d.soc += dropped.eq(dropped + 1)
            with m.State("RECV"):
                m.d.soc += f_own.eq(f_own | t_txa)
                with m.If(t_cap):
                    m.d.soc += f_acked.eq(1)
                with m.If(ctl_wr):                         # slot / enable changed mid-frame: abandoned
                    m.d.soc += dropped.eq(dropped + 1)
                    m.next = "IDLE"
                with m.Elif(t_eof):
                    m.d.soc += [f_crc.eq(t_crc), f_ar.eq(t_ar), fin.eq(R.DESC_DELAY)]
                    with m.If(t_crc | keep_bad):
                        m.next = "FIN"
                    with m.Else():
                        m.next = "IDLE"
                with m.Elif(t_stb & (cnt < R.FRAME_BYTES)):
                    m.d.comb += rw.en.eq(1 << cnt[0:2])
                    m.d.soc += cnt.eq(cnt + 1)
            with m.State("FIN"):                           # the ACK decision (scheduled, FP) lands in these clocks
                with m.If(t_cap):
                    m.d.soc += f_acked.eq(1)
                m.d.soc += fin.eq(fin - 1)
                with m.If(fin == 0):
                    m.d.comb += desc.w_en.eq(1)
                    m.d.soc += wslot.eq(wslot + 1)
                    m.next = "IDLE"
        pop = wr & at("X_OTR_RX_POP") & desc.r_rdy
        m.d.comb += desc.r_en.eq(pop)
        with m.If(pop):
            m.d.soc += rslot.eq(rslot + 1)
        d = desc.r_data
        rx_ready = desc.r_rdy
        case("X_OTR_RX_STAT", Cat(dropped, desc.level, C(0, 16 - len(desc.level) - 1), rx_ready))
        case("X_OTR_RX_DESC", Mux(rx_ready, Cat(d[0:30], C(0, 2)), 0))
        case("X_OTR_RX_SOF", Mux(rx_ready, d[30:54], 0)); case("X_OTR_RX_SOF_US", Mux(rx_ready, d[54:86], 0))
        bbase = (R.MAP["X_OTR_RX_BUF"] & 0xFFF) >> 2
        buf_rd = rd & (page == R.OTR_PAGE) & (widx >= bbase) & (widx < bbase + R.RX_BUF_WORDS)
        m.d.comb += rr.addr.eq(Cat(widx[0:5], rslot))

        # ---- MAC event FIFO: src_mac_events words as they leave the radio --------------------------------------------
        m.submodules.otr_ev = evf = DomainRenamer("soc")(SyncFIFO(width=32, depth=R.EV_DEPTH))
        src = self.mac_word[26:32]
        ev_in = ev_on & self.mac_stb & _any(src == s for s in P.src_mac_events)
        ev_drop = Signal(16)
        m.d.comb += [evf.w_data.eq(self.mac_word), evf.w_en.eq(ev_in & evf.w_rdy)]
        with m.If(ev_in & ~evf.w_rdy):
            m.d.soc += ev_drop.eq(ev_drop + 1)
        m.d.comb += evf.r_en.eq(rd & at("X_OTR_EV_POP") & evf.r_rdy)
        case("X_OTR_EV_POP", Mux(evf.r_rdy, evf.r_data, 0))
        case("X_OTR_EV_STAT", Cat(ev_drop, evf.level, C(0, 16 - len(evf.level) - 1), evf.r_rdy))

        # ---- energy: live and peak per slot ---------------------------------------------------------------------------
        peaks = [Signal(8, name=f"otr_peak{k}") for k in range(nz)]
        clr = Mux(wr & at("X_OTR_ED_CLR"), wdat[0:nz], 0)
        for k in range(nz):
            with m.If(clr[k]):
                m.d.soc += peaks[k].eq(0)
            with m.Elif(self.z_energy[k] > peaks[k]):
                m.d.soc += peaks[k].eq(self.z_energy[k])
        zero = C(0, 8)
        for w in range(3):
            live = [self.z_energy[4 * w + i] if 4 * w + i < nz else zero for i in range(4)]
            pk = [peaks[4 * w + i] if 4 * w + i < nz else zero for i in range(4)]
            case(f"X_OTR_ED_LIVE{w}", Cat(*live)); case(f"X_OTR_ED_PEAK{w}", Cat(*pk))

        # ---- LO-away bit: the host's (op_rcp_control, survives a core reset) OR the gateware's -------------------------
        host_away = Signal()
        hc = self.host_cmd
        with m.If(hit(P.op_rcp_control) & hc[8]):
            m.d.sync += host_away.eq(hc[0])
        away = Signal(); away_d = Signal(); moved = Signal()
        m.d.comb += away.eq(host_away | self.lo_away_hw)
        m.d.sync += away_d.eq(away)
        lo_irq = away != away_d
        with m.If(lo_irq):
            m.d.soc += moved.eq(1)
        with m.Elif(wr & at("X_OTR_LO") & wdat[1]):
            m.d.soc += moved.eq(0)
        case("X_OTR_LO", Cat(away, moved, host_away, self.lo_away_hw))

        # ---- the receive gain index, already in this clock domain -------------------------------------------------------
        case("X_OTR_RXGAIN", Cat(self.gain_index[0:7], C(0, 24), self.gain_index[7]))
        # ---- the radio's capability word (the firmware picks its SOF latency by a bit of it) ------------------
        case("X_OTR_FLAGS2", self.capabilities)

        # ---- TX-buffer ownership --------------------------------------------------------------------------------------
        owned = Signal(); refused = Signal(); lapses = Signal(8); idle_t = Signal(R.OWN_IDLE_LIMIT_LOG2 + 1)
        host_ref = Signal(16); cpu_ref = Signal(16); hist = Signal(R.OWN_HISTORY)
        lapse = Signal()
        host_rel = hit(P.op_rcp_control) & hc[9]
        own_wr = wr & at("X_OTR_TX_OWN")
        st = dict(hbuf_now=Signal(), cbuf_now=Signal())     # driven by gate(): buffer words passing this clock
        m.d.sync += hist.eq(Cat(st["hbuf_now"], hist[:-1]))
        with m.If(own_wr & wdat[0]):
            grant = self.buf_idle & ~hist.any() & ~st["hbuf_now"]
            m.d.soc += [owned.eq(owned | grant), refused.eq(~(owned | grant)), idle_t.eq(0)]
        with m.Elif(own_wr):
            m.d.soc += owned.eq(0)
        with m.Elif(owned & (host_rel | idle_t[R.OWN_IDLE_LIMIT_LOG2])):
            m.d.comb += lapse.eq(1)
            m.d.soc += owned.eq(0)
        with m.Elif(owned & ~self.buf_active & ~st["cbuf_now"]):
            m.d.soc += idle_t.eq(idle_t + 1)
        with m.Else():
            m.d.soc += idle_t.eq(0)
        with m.If(lapse):
            m.d.sync += lapses.eq(lapses + 1)
        case("X_OTR_TX_OWN", Cat(owned, refused, ~self.buf_idle | self.buf_active, C(0, 5), lapses))
        case("X_OTR_TX_REFUSED", Cat(host_ref, cpu_ref))

        def gate(w, stb, from_cpu):
            op = w[24:32]
            is_buf = _any(op == o for o in P.buffer_ops)
            is_go = _any(op == o for o in P.go_ops)
            grd = _any([(op == P.guard_config_op) & _in(w[16:22], P.guard_config_fields),
                        *(op == o for o in P.guard_ops), *(_in(op, (r,)) for r in P.guard_op_ranges)])
            h_ref = stb & ~from_cpu & ((owned & is_buf) | (guard_on & grd))
            c_ref = stb & from_cpu & ~owned & is_buf
            refuse = Signal(name="otr_refuse")
            m.d.comb += [refuse.eq(h_ref | c_ref), st["hbuf_now"].eq(stb & ~from_cpu & is_buf & ~h_ref),
                         st["cbuf_now"].eq(stb & from_cpu & is_buf & ~c_ref),
                         self.otr_refused_go.eq(stb & ~from_cpu & owned & is_go)]
            with m.If(h_ref):
                m.d.sync += host_ref.eq(host_ref + 1)
            with m.If(c_ref):
                m.d.sync += cpu_ref.eq(cpu_ref + 1)
            return refuse

        # ---- the Spinel mailbox ---------------------------------------------------------------------------------------
        m.submodules.srxf = srxf = DomainRenamer("soc")(SyncFIFOBuffered(width=9, depth=R.SMBX_RX_DEPTH))
        m.submodules.stxf = stxf = DomainRenamer("soc")(SyncFIFOBuffered(width=9, depth=R.SMBX_TX_DEPTH))
        s_drop = Signal(16)
        m.d.comb += [srxf.w_data.eq(hc[0:9]), srxf.w_en.eq(hit(P.op_rcp_mailbox) & run)]
        with m.If(hit(P.op_rcp_mailbox) & ~(run & srxf.w_rdy)):
            m.d.sync += s_drop.eq(s_drop + 1)
        s_wr = wr & (at("X_SMBX_TX") | at("X_SMBX_TX_EOP"))
        m.d.comb += [stxf.w_data.eq(Mux(at("X_SMBX_TX_EOP"), 0x100, wdat[0:8])), stxf.w_en.eq(s_wr & stxf.w_rdy),
                     srxf.r_en.eq(rd & at("X_SMBX_RX") & srxf.r_rdy)]
        case("X_SMBX_RX", Cat(srxf.r_data[0:8], srxf.r_rdy, srxf.r_data[8]))
        case("X_SMBX_RX_LEVEL", srxf.level); case("X_SMBX_TX_SPACE", R.SMBX_TX_DEPTH - stxf.level)
        case("X_SMBX_RX_DROPPED", s_drop)
        m.d.sync += self.spl_room.eq(~run | (srxf.level <= R.SMBX_RX_DEPTH - MBX_SLACK))
        cnt46 = Signal(16); turn46 = Signal()

        m.d.comb += self.otr_stat.eq(Cat(owned, guard_on, host_away, away, C(0, 4), lapses, host_ref))
        irq_level = Cat(rx_ready, evf.r_rdy, srxf.r_rdy, stxf.level < R.SMBX_TX_DEPTH // 2)
        return dict(irq_level=irq_level, lo_irq=lo_irq, lapse_irq=lapse, stall=s_wr & ~stxf.w_rdy, cases=cases,
                    buf_rd=buf_rd, buf_data=rr.data, stxf=stxf, cnt46=cnt46, turn46=turn46, src=P.src_rcp_mailbox,
                    gate=gate)
