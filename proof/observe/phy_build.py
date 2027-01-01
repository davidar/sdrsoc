# SPDX-License-Identifier: MIT
"""Local-only integration build. Needs the sibling MegaPhy sources."""
from pathlib import Path
from amaranth import Signal
from megagw.top.megaphy import MegaPhy, ZIGBEE
from megagw.top.socradio import soc_verilog
from sdrsoc.sim.joint.bench import ObservedSoc, command_probes
from sdrsoc.sim.tools import firmware, verilate

OPTIONS = dict(zigbee=[z for z in ZIGBEE if z[0] in (11, 12, 13, 16)], ble=[(38, -3)],
               global_slots=True, ble_ll=True, soc=True, ot_rcp=True, soc_core="min_strict",
               soc_aes="aesccm", channelizer=False)


def observe(dut):
    # Construct MegaPhy first so its option-dependent port mixins are installed.
    original = dut.elaborate

    def elaborate(platform):
        m = original(platform)
        s = dut.soc_inst
        # MegaPhy creates its Soc while elaborating. Attach the joint bench's
        # passive callback before Amaranth elaborates that child.
        s.probes = dut.probes
        s._observe_commands = ObservedSoc._observe_commands.__get__(s)
        m.d.comb += [dut.running.eq(s.run), dut.merged.eq(s.cmd_out), dut.passed.eq(s.cmd_out_stb)]
        return m

    dut.elaborate = elaborate


def build():
    fw = firmware("SDRSOC_OTRCP_FW")
    dut = MegaPhy(soc_firmware=fw, **OPTIONS)
    observe(dut)
    dut.probes = command_probes()
    dut.running = Signal(name="running")
    dut.merged = Signal(32, name="merged")
    dut.passed = Signal(name="passed")
    ports = [dut.i_in, dut.q_in, dut.stb_in, dut.pkt, dut.pkt_stb, dut.cmd, dut.cmd_stb,
             dut.cmd_ready, dut.tx_i, dut.tx_q, dut.tx_stb, dut.tx_active, dut.otr_flags2,
             dut.running, dut.merged, dut.passed, *dut.probes]
    sources = [Path(__file__).resolve().with_name("phy.cpp"), *soc_verilog(OPTIONS["soc_core"], OPTIONS["soc_aes"])]
    return verilate("progress-phy", dut, "phy", ports, sources,
                    ["--cc", "--exe", "--build", "-j", "4", "--no-timing", "--top-module", "phy",
                     "-Wno-UNOPTFLAT", "-CFLAGS", "-O2"])


if __name__ == "__main__":
    print(build())
