# SPDX-License-Identifier: MIT
"""The bench: the Soc with all that a BLE + Thread design uses (IO page 9, AesCcm on page 7, the bus port), on Verilator and driven event by
event from Python (bench.cpp), so that the peers of peer.py can react to what the firmware does. The firmware is loaded as a host
does it: op_load words while the core is held, read back through the bus port, then run.

    b = Bench("stock", slow=0); b.load(fw); b.at(clock, fn); b.run(until)

core: a name of cores.CORES, or a Verilog file whose module has the file's name and the other cores' ports. slow=K: K extra clocks per
instruction fetch (a wrapper holds the instruction bus's strobe back), to see that the firmware's counters notice.
A monitor inside the core prints the stretches with interrupts masked and the core awake (mstatus.MIE = 0, no wfi), and the
clocks spent in wfi: the truth that the firmware's own counters are compared with.
"""
import functools, hashlib, heapq, itertools, re, subprocess
from pathlib import Path

from amaranth import *

from ... import cores
from ...soc import Soc, load_firmware
from .. import fwradio as F
from ..fwradio import FIRMWARE_RADIO as P, word
from ..tools import BUILD, lock, verilate

HERE = Path(__file__).resolve().parent
KINDS = {k: i + 1 for i, k in enumerate(("cmd", "bsof", "bbyte", "beof", "zsof", "zbyte", "zeof", "zack", "ll", "mac", "state",
                                        "energy", "flags2", "rxgain", "ramrd", "ramwr", "dbgrd"))}
MASK_MIN = 240                         # clocks: masked stretches shorter than 2 us are not printed
MON = """
  reg [31:0] mon_cyc = 0, mon_off = 0, mon_pc = 0, mon_idle = 0; reg mon_trap = 0;                    // joint/bench.py
  wire mon_masked = ~CsrPlugin_mstatus_MIE & ~CsrPlugin_inWfi & ~reset;
  always @(posedge clk) begin
    mon_cyc <= mon_cyc + 1;
    if (CsrPlugin_inWfi) mon_idle <= mon_idle + 1;
    if (CsrPlugin_interruptJump) mon_trap <= 1; else if (CsrPlugin_mstatus_MIE) mon_trap <= 0;
    if (mon_masked) begin if (mon_off == 0) mon_pc <= lastStagePc; mon_off <= mon_off + 1; end
    else begin
      if (mon_off >= MASKMIN) $display("M %0d %0d %0d %0d", mon_cyc, mon_off, mon_pc, mon_trap);
      mon_off <= 0;
    end
    if (mon_cyc[19:0] == 0) $display("L %0d %0d", mon_cyc, mon_idle);
  end
endmodule
"""


def core_path(core): return cores.path(core) if core in cores.CORES else Path(core)


def core_source(core, slow):
    """(module name, Verilog text): the netlist with the monitor in it, behind the slow-fetch wrapper when slow > 0"""
    v = core_path(core); t = v.read_text(); name = v.stem
    inner = name + ("_core" if f"module {name}_core " in t else "")
    a = t.index(f"module {inner} "); b = t.index("\nendmodule", a)
    t = t[:b] + MON.replace("MASKMIN", str(MASK_MIN)) + t[b + len("\nendmodule"):]
    if not slow:
        return name, t
    ports = re.search(rf"^module {name} \((.*?)\);", t, re.S | re.M).group(1).replace("output reg ", "output wire")
    names = [re.search(r"(\w+)\s*$", p).group(1) for p in ports.split(",")]
    con = ", ".join(f".{n}({'stb' if n == 'iBusWishbone_STB' else n})" for n in names)
    w = (f"\nmodule {name}_slow{slow} (\n{ports});\n  wire stb; reg [7:0] w = 0;\n"
         f"  always @(posedge clk) w <= (reset | ~stb | iBusWishbone_ACK) ? 8'd0 : (w == 8'd{slow} ? w : w + 8'd1);\n"
         f"  assign iBusWishbone_STB = stb & (w == 8'd{slow});\n  {name} u ({con});\nendmodule\n")
    return f"{name}_slow{slow}", t + w


def command_probes():
    return [Signal(width, name="probe_" + name) for name, width in
                    [("put", 1), ("data", 32), ("level", 7), ("pop", 1), ("head", 32), ("take", 1), ("cpu", 1), ("ready", 1),
                     ("accept", 2), ("read", 2), ("hci", 9), ("spinel", 9)]]


class ObservedSoc(Soc):
    def _observe_commands(self, m, cmdf, merge, rxf, srxf):
        values = [cmdf.w_en & cmdf.w_rdy, cmdf.w_data, cmdf.level, cmdf.r_en & cmdf.r_rdy,
                  cmdf.r_data, merge.cpu_take, merge.out_stb & merge.out_cpu, merge.cpu_rdy,
                  Cat(rxf.w_en & rxf.w_rdy, srxf.w_en & srxf.w_rdy),
                  Cat(rxf.r_en & rxf.r_rdy, srxf.r_en & srxf.r_rdy), rxf.r_data, srxf.r_data]
        for probe, value in zip(self.probes, values, strict=True):
            m.d.comb += probe.eq(value)


class Top(Elaboratable):
    def __init__(self, module, wdt_feed=False, bank257=False):
        self.bank257 = bank257
        self.soc = s = ObservedSoc([], radio=P, otrcp=True, aes="aesccm", eb=True, wdt_feed=wdt_feed, trng="model")
        s.core = module                                      # what core_source made, in place of the one the Soc would take
        sg = lambda n, w=1: Signal(w, name=n)
        self.b_pos, self.b_rssi, self.b_data = sg("b_pos", 5), sg("b_rssi", 16), sg("b_data", 8)
        self.b_sof, self.b_stb, self.b_eof, self.b_crc = sg("b_sof"), sg("b_stb"), sg("b_eof"), sg("b_crc")
        self.z_slot, self.z_rssi, self.z_data = sg("z_slot", 4), sg("z_rssi", 8), sg("z_data", 8)
        self.z_sof, self.z_stb, self.z_eof, self.z_crc, self.z_ar = (sg(n) for n in ("z_sof", "z_stb", "z_eof", "z_crc", "z_ar"))
        self.z_energy = sg("z_energy", 8)
        self.ports = [s.host_cmd, s.host_stb, s.host_ready, s.cmd_out, s.cmd_out_stb, s.word, s.valid, s.now, s.ll_word, s.ll_stb,
                      s.z_ack_cap, s.z_ack_slot, s.z_ack_fp, s.tx_active, s.mac_word, s.mac_stb, s.buf_idle, s.buf_active,
                      s.lo_away_hw, s.otr_refused_go, s.otr_stat, s.gain_index, s.capabilities, *s.xb_ports(), s.run, s.halted,
                      self.b_pos, self.b_rssi, self.b_data, self.b_sof, self.b_stb, self.b_eof, self.b_crc, self.z_slot, self.z_rssi,
                      self.z_data, self.z_sof, self.z_stb, self.z_eof, self.z_crc, self.z_ar, self.z_energy]
        s.probes = command_probes()
        self.ports.extend(s.probes)
        if wdt_feed:
            self.ports.append(s.wdt_feed)

    def elaborate(self, platform):
        m = Module()
        m.submodules.soc = s = self.soc
        for k in range(len(s.rx_data)):
            hit = self.b_pos == k
            m.d.comb += [s.rx_sof[k].eq(self.b_sof & hit), s.rx_stb[k].eq(self.b_stb & hit), s.rx_eof[k].eq(self.b_eof & hit),
                         s.rx_crc[k].eq(self.b_crc & hit), s.rx_data[k].eq(self.b_data), s.rx_rssi[k].eq(self.b_rssi)]
        for k in range(len(s.z_data)):
            hit = self.z_slot == k
            m.d.comb += [s.z_sof[k].eq(self.z_sof & hit), s.z_stb[k].eq(self.z_stb & hit), s.z_eof[k].eq(self.z_eof & hit),
                         s.z_crc[k].eq(self.z_crc & hit), s.z_ar[k].eq(self.z_ar & hit), s.z_data[k].eq(self.z_data),
                         s.z_rssi[k].eq(self.z_rssi), s.z_energy[k].eq(self.z_energy)]
        now = Signal(24); ph = Signal()                       # a 60 MS/s strobe every second clock
        m.d.sync += [ph.eq(~ph), s.now_stb.eq(ph)]
        with m.If(ph):
            m.d.sync += now.eq(now + 1)
        m.d.comb += [s.now.eq(now), s.ready.eq(1), s.status.eq(3 if self.bank257 else 1)]   # X_SYS_STATUS: [0] BLE TX scale, [1] the 257-byte BLE bank
        return m


@functools.cache
def build(core, slow=0, wdt_feed=False, bank257=False):
    name, text = core_source(core, slow)
    v = BUILD / "joint" / f"{name}-{hashlib.sha256(text.encode()).hexdigest()[:16]}.v"
    with lock(BUILD / "joint"):
        if not v.exists(): v.write_text(text)
    top = Top(name, wdt_feed, bank257)
    ops = {"OP_MAILBOX": P.op_mailbox, "OP_LOAD": P.op_load, "OP_RCP_MAILBOX": P.op_rcp_mailbox,
           **{n: getattr(F, n) for n in ("OP_BLE_AT", "OP_BLE_CTL", "OP_GO", "OP_GO_RAW")}}
    return verilate("joint", top, "top", top.ports, [v, HERE / "bench.cpp"],
                    ["--cc", "--exe", "--build", "-j", "4", "--no-timing", "--top-module", "top", "-CFLAGS", " ".join(["-O2", *(f"-D{k}={x}" for k, x in ops.items())])])


class Bench:
    """The running simulation. Hooks: on_cmd(clock, now, word) per merged command word, on_word(clock, now, word) per packet
    word; at(clock, fn) calls fn(clock) when the simulation gets there (never earlier than the present clock)."""

    def __init__(self, core, slow=0, wdt_feed=False, bank257=False, *, trace=None):
        args = [str(build(core, slow, wdt_feed, bank257))]
        if trace is not None:
            args.append(str(trace))
        self.p = subprocess.Popen(args, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True,
                                  bufsize=1 << 16)
        self.cyc, self.now = 0, 0
        self.q, self.seq = [], itertools.count()
        self.on_cmd, self.on_word = [], []
        self.masked, self.idle, self.refused = [], [], []    # monitor: (clock at the end, clocks, pc, 1 = in a trap); (clock, wfi clocks)
        self._x = []

    def push(self, at, kind, a=0, b=0):
        self.p.stdin.write(f"p {int(at)} {KINDS[kind]} {a} {b}\n")

    def at(self, clock, fn):
        heapq.heappush(self.q, (max(int(clock), self.cyc), next(self.seq), fn))

    def _until(self, clock):
        self.p.stdin.write(f"r {int(clock)}\n"); self.p.stdin.flush()
        ev = []
        for l in self.p.stdout:
            f = l.split()
            if f[0] == "=":
                self.cyc, self.now = int(f[1]), int(f[2]); break
            ev.append(f)
        else:
            raise RuntimeError("the simulation died")
        for f in ev:
            if f[0] in "CW":
                for h in (self.on_cmd if f[0] == "C" else self.on_word):
                    h(int(f[1]), int(f[2]), int(f[3], 16))
            elif f[0] == "M": self.masked.append(tuple(map(int, f[1:])))
            elif f[0] == "L": self.idle.append((int(f[1]), int(f[2])))
            elif f[0] == "X": self._x.append(None if f[1] == "err" else int(f[1], 16))
            elif f[0] == "G": self.refused.append(int(f[1]))

    def run(self, until):
        while self.cyc < until:
            n = min(self.q[0][0], until) if self.q else until
            if n > self.cyc:
                self._until(n)
            while self.q and self.q[0][0] <= self.cyc:
                heapq.heappop(self.q)[2](self.cyc)

    def host(self, words, at=None, gap=4):
        """host command words, one every `gap` clocks; returns the clock of the last one"""
        t = max(int(at or 0), self.cyc + 2)
        for k, w in enumerate(words):
            self.push(t + gap * k, "cmd", w)
        return t + gap * (len(words) - 1)

    def xb(self, kind, a, b=0):
        """one access on the bus port -> the word read, None = refused (bus error)"""
        self._x = []
        self.push(self.cyc + 2, kind, a, b)
        for _ in range(2000):
            self._until(self.cyc + 64)
            if self._x:
                return self._x[0]
        raise RuntimeError("no answer from the bus port")

    def load(self, fw, check=97):
        """hold, op_load words, read back every `check`-th word through the RAM window, run"""
        words = load_firmware(fw)
        self._until(20)
        w = [word(P.op_control), word(P.op_load)]
        for x in words:
            w += [word(P.op_load, 1 << 22 | x & 0xFFFF), word(P.op_load, 2 << 22 | x >> 16)]
        self._until(self.host(w, gap=2) + 8)
        for k in range(0, len(words), check):
            got = self.xb("ramrd", k)
            assert got == words[k], (hex(4 * k), got, words[k])
        self.t_run = self.host([word(P.op_control, 1)])
        self._until(self.t_run + 2)

    def hold_and_read(self, addr, n):
        """hold the core and read n RAM words from byte address addr (a post-mortem; the core does not run on)"""
        self._until(self.host([word(P.op_control)]) + 8)
        return [self.xb("ramrd", addr // 4 + k) for k in range(n)]

    def close(self):
        self.p.stdin.write("q\n"); self.p.stdin.flush(); self.p.wait(timeout=20)
