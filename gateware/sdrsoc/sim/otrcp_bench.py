# SPDX-License-Identifier: MIT
"""The Soc with IO page 9 (otrcp=True) on Verilator, with programs/otrcp_stub.c on its core, which does on request what OpenThread's port
would do, or with the real firmware. The testbench plays a list of events into the ports that the radio drives, and prints what the
Soc sends: merged command words (C), packet words (W), refused host GOs (G), and at the end OTR_STAT (S). tests/test_otrcp.py uses it.

    r = run(stim, cycles[, firmware])   stim: [(clock, kind, slot, data)], see KINDS; returns dict(cmds, words, gos, stat, ram)
"""
import functools
import re
import subprocess
import tempfile
from pathlib import Path

from amaranth import *

from .. import otrcp_regs as R
from ..soc import Soc, verilog_files
from . import programs
from .fwradio import FIRMWARE_RADIO, word
from .tools import BUILD, lock, verilate

NZ = FIRMWARE_RADIO.zigbee_slots
KINDS = dict(cmd=1, sof=2, byte=3, eof=4, energy=5, mac=6, ack=7, state=8, rxgain=9, flags2=10)


class OtrSoc(Elaboratable):
    def __init__(self, firmware, zthread=False):
        self.soc = Soc(firmware, radio=FIRMWARE_RADIO, otrcp=True, zthread=zthread, trng="model")
        s = self.soc
        self.zd = Signal(8 * NZ, name="zd"); self.zr = Signal(8 * NZ, name="zr"); self.ze = Signal(8 * NZ, name="ze")
        self.ports = [s.host_cmd, s.host_stb, s.host_ready, s.cmd_out, s.cmd_out_stb, s.word, s.valid,
                      s.z_sof, s.z_stb, s.z_eof, s.z_crc, s.z_ar, self.zd, self.zr, self.ze,
                      s.z_ack_cap, s.z_ack_slot, s.z_ack_fp, s.tx_active, s.mac_word, s.mac_stb, s.buf_idle,
                      s.buf_active, s.lo_away_hw, s.otr_refused_go, s.spl_room, s.otr_stat, s.gain_index, s.capabilities]

    def elaborate(self, platform):
        m = Module()
        m.submodules.soc = s = self.soc
        for k in range(NZ):
            m.d.comb += [s.z_data[k].eq(self.zd[8 * k:8 * k + 8]), s.z_rssi[k].eq(self.zr[8 * k:8 * k + 8]),
                         s.z_energy[k].eq(self.ze[8 * k:8 * k + 8])]
        now = Signal(24); ph = Signal()                       # a 60 MS/s strobe every second clock
        m.d.sync += [ph.eq(~ph), s.now_stb.eq(ph)]
        with m.If(ph):
            m.d.sync += now.eq(now + 1)
        m.d.comb += [s.now.eq(now), s.ready.eq(1)]
        return m


TB = r"""
`timescale 1ps/1ps
module tb;
  reg clk = 0, rst = 1; integer cyc = 0, ns = 0, cycles = 100000;
  reg [95:0] st [0:65535];
  initial begin $readmemh("stim.hex", st); if (!$value$plusargs("cycles=%d", cycles)) cycles = 100000; end
  always #4167 clk = ~clk;
  reg [31:0] host_cmd = 0; reg host_stb = 0;
  reg [10:0] z_sof = 0, z_stb = 0, z_eof = 0, z_crc = 0, z_ar = 0; reg [87:0] zd = 0, zr = 0, ze = 0;
  reg z_ack_cap = 0; reg [3:0] z_ack_slot = 0; reg z_ack_fp = 0; reg tx_active = 0;
  reg [31:0] mac_word = 0; reg mac_stb = 0; reg buf_idle = 1, buf_active = 0, lo_away_hw = 0; reg [7:0] rx_gain = 0; reg [31:0] flags2 = 0;
  wire host_ready, cmd_out_stb, valid, otr_refused_go, spl_room; wire [31:0] cmd_out, word, otr_stat;
  wire [7:0] kind = st[ns][63:56]; wire [3:0] slot = st[ns][43:40]; wire [31:0] dat = st[ns][31:0];
  always @(posedge clk) begin
    cyc <= cyc + 1; if (cyc == 8) rst <= 0;
    host_stb <= 0; z_sof <= 0; z_stb <= 0; z_eof <= 0; z_crc <= 0; z_ar <= 0; z_ack_cap <= 0; mac_stb <= 0;
    if (st[ns][95:64] != 32'hFFFFFFFF && cyc >= st[ns][95:64]) begin
      ns <= ns + 1;
      case (kind)
        1: begin host_cmd <= dat; host_stb <= 1; end
        2: begin z_sof[slot] <= 1; zr[slot*8 +: 8] <= dat[7:0]; end
        3: begin z_stb[slot] <= 1; zd[slot*8 +: 8] <= dat[7:0]; end
        4: begin z_eof[slot] <= 1; z_crc[slot] <= dat[0]; z_ar[slot] <= dat[1]; end
        5: ze[slot*8 +: 8] <= dat[7:0];
        6: begin mac_word <= dat; mac_stb <= 1; end
        7: begin z_ack_cap <= 1; z_ack_slot <= slot; z_ack_fp <= dat[0]; end
        8: begin buf_idle <= dat[0]; buf_active <= dat[1]; lo_away_hw <= dat[2]; tx_active <= dat[3]; end
        9: rx_gain <= dat[7:0];
        10: flags2 <= dat;
      endcase
    end
    if (cmd_out_stb) $display("C %0d %08x", cyc, cmd_out);
    if (valid) $display("W %0d %08x", cyc, word);
    if (otr_refused_go) $display("G %0d", cyc);
    if (cyc == cycles) begin
      $display("S %08x", otr_stat);
      if ($test$plusargs("dump")) $writememh("ram.hex", dut.soc.ram);   // the RAM at the end (stack paint)
      $finish;
    end
  end
  top dut (.clk(clk), .rst(rst), .host_cmd(host_cmd), .host_stb(host_stb), .host_ready(host_ready),
           .cmd_out(cmd_out), .cmd_out_stb(cmd_out_stb), .word(word), .valid(valid),
           .z_sof(z_sof), .z_stb(z_stb), .z_eof(z_eof), .z_crc(z_crc), .z_ar(z_ar), .zd(zd), .zr(zr), .ze(ze),
           .z_ack_cap(z_ack_cap), .z_ack_slot(z_ack_slot), .z_ack_fp(z_ack_fp), .tx_active(tx_active),
           .mac_word(mac_word), .mac_stb(mac_stb), .buf_idle(buf_idle), .buf_active(buf_active),
           .lo_away_hw(lo_away_hw), .otr_refused_go(otr_refused_go), .spl_room(spl_room), .otr_stat(otr_stat),
           .rx_gain(rx_gain), .flags2(flags2));
endmodule
"""


@functools.cache
def build(firmware, zthread=False):
    top = OtrSoc(firmware, zthread)
    with lock(BUILD / "otrcp"):
        tb = BUILD / "otrcp" / "tb.v"
        if not tb.exists() or tb.read_text() != TB: tb.write_text(TB)
    return verilate("otrcp", top, "top", top.ports, [*verilog_files(), tb], ["--binary", "--timing", "--top-module", "tb"])


def stim_line(at, kind, slot=0, data=0):
    return f"{(at << 64) | (KINDS[kind] << 56) | (slot << 40) | (data & 0xFFFFFFFF):024x}\n"


START = 20                     # the host's op_control run word (after reset, as on hardware)


def run(stim, cycles, firmware=None, dump=False, zthread=False):
    """stim: [(clock, kind, slot, data)], at most one entry per clock (applied in clock order). firmware: the RAM
    image (default the stub). dump: also return the RAM's
    words at the end (`ram`, a list). zthread: X_OTR_CAPS shows the Thread block (the bench has none: its command
    words come out with the rest)."""
    exe = build(firmware or programs.build("otrcp_stub"), zthread)
    stim = sorted([(START, "cmd", 0, word(FIRMWARE_RADIO.op_control, 1))] + list(stim), key=lambda e: e[0])
    with tempfile.TemporaryDirectory(prefix="otrcp-") as w:
        w = Path(w)
        (w / "stim.hex").write_text("".join(stim_line(*e) for e in stim) + "f" * 24 + "\n")
        out = subprocess.run([str(exe), f"+cycles={cycles}"] + (["+dump"] if dump else []), cwd=w, check=True,
                             capture_output=True, text=True).stdout
        ram = [int(t, 16) for t in re.sub(r"//[^\n]*", "", (w / "ram.hex").read_text()).split()
               if not t.startswith("@")] if dump else None
    return dict(ram=ram, cmds=[(int(c), int(v, 16)) for c, v in re.findall(r"^C (\d+) ([0-9a-f]+)", out, re.M)],
                words=[(int(c), int(v, 16)) for c, v in re.findall(r"^W (\d+) ([0-9a-f]+)", out, re.M)],
                gos=[int(c) for c in re.findall(r"^G (\d+)", out, re.M)],
                stat=int(re.search(r"^S ([0-9a-f]+)", out, re.M).group(1), 16))


# ---- helpers for the tests ------------------------------------------------------------------------------------------
def req(at, payload, gap=4):
    """A Spinel-mailbox request: op_rcp_mailbox words from clock `at`, one every `gap` clocks."""
    return [(at + gap * k, "cmd", 0, w) for k, w in enumerate(R.rx2_words(FIRMWARE_RADIO, payload))]


def frame(at, slot, psdu, rssi=40, crc=True, ar=False, gap=8):
    """802.15.4 receiver taps for one frame on `slot`: SOF, a byte every `gap` clocks, EOF."""
    out = [(at, "sof", slot, rssi)]
    for k, b in enumerate(psdu):
        out.append((at + gap * (k + 1), "byte", slot, b))
    out.append((at + gap * (len(psdu) + 1), "eof", slot, int(crc) | int(ar) << 1))
    return out


def replies(r):
    """The stub's answers: datagrams (bytes) in order, each checked against its EOP count."""
    dg = R.spinel_datagrams(FIRMWARE_RADIO, [w for _c, w in r["words"]])
    assert all(ok for _b, ok in dg), dg
    return [b for b, _ok in dg]
