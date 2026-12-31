# SPDX-License-Identifier: MIT
"""RadioPort (radio.py): the refusing default of the CPU-word filter, the checks on its numbers, and Soc built for a radio that is not
the firmware's (example_radio.py)."""
import dataclasses

import pytest
from amaranth import Module
from amaranth.back import rtlil
from amaranth.sim import Simulator

from sdrsoc import soc
from sdrsoc.example_radio import EXAMPLE_RADIO as EX
from sdrsoc.radio import RadioPort
from sdrsoc.soc import CmdMerge, Soc

KW = {f.name: getattr(EX, f.name) for f in dataclasses.fields(EX)}


def test_a_port_without_the_cpu_word_mask_refuses():
    """SAFETY: leaving the mask out (or None) is an error, never "the CPU may send anything"; an empty mask must be written down"""
    kw = {k: v for k, v in KW.items() if k != "cpu_forbidden_bits"}
    with pytest.raises(ValueError, match="cpu_forbidden_bits not given"): RadioPort(**kw)
    with pytest.raises(ValueError, match="cpu_forbidden_bits not given"): RadioPort(**kw, cpu_forbidden_bits=None)
    with pytest.raises(ValueError, match="cpu_forbidden_bits not given"): dataclasses.replace(EX, cpu_forbidden_bits=None)
    assert RadioPort(**kw, cpu_forbidden_bits=()).cpu_forbidden_bits == ()
    with pytest.raises(dataclasses.FrozenInstanceError): EX.cpu_forbidden_bits = ()


def test_nothing_builds_without_a_port():
    for f in (lambda: Soc([]), lambda: CmdMerge(), lambda: Soc([], radio=None), lambda: CmdMerge(None), lambda: Soc([], radio=KW)):
        with pytest.raises(TypeError): f()


@pytest.mark.parametrize("bad", [dict(cpu_forbidden_bits=((0x8F, 0),)), dict(cpu_forbidden_bits=((0x8F, 1 << 24),)),
                                 dict(cpu_forbidden_bits=((0x8F, 1), (0x8F, 2))), dict(cpu_forbidden_bits=[(0x8F, 1)]),
                                 dict(stamp_rate=61_440_000), dict(stamp_rate=65_000_000), dict(ble_positions=33), dict(zigbee_slots=13),
                                 dict(op_load=0x02), dict(op_load=0x82), dict(go_ops=(0x84,)), dict(src_mailbox=2), dict(src_mac_events=())])
def test_numbers_the_gateware_cannot_carry_refuse(bad):
    with pytest.raises(ValueError, match="RadioPort: "): dataclasses.replace(EX, **bad)


def test_the_captures_a_radio_lists():
    from sdrsoc.radio import CapturePort as C
    for bad in (dict(name="A"), dict(name="a b"), dict(positions=0), dict(positions=33), dict(buf_len=6), dict(buf_len=512), dict(kind="ring")):
        with pytest.raises(ValueError, match="CapturePort: "): C(**(dict(name="a", positions=1) | bad))
    a = C(name="a", positions=1)
    for bad in ((a, a), [a], ("a",), tuple(C(name="c%d" % k, positions=1) for k in range(9))):
        with pytest.raises(ValueError, match="RadioPort: "): dataclasses.replace(EX, captures=bad)
    soc = Soc([], radio=dataclasses.replace(EX, captures=(a, C(name="b", positions=3))))
    assert [s.name for s in soc.ports() if s.name.startswith("cap_")] == [
        "cap_a_sof", "cap_a_stb", "cap_a_eof", "cap_a_crc", "cap_a_data0", "cap_a_rssi0", "cap_b_sof", "cap_b_stb", "cap_b_eof", "cap_b_crc",
        "cap_b_data0", "cap_b_data1", "cap_b_data2", "cap_b_rssi0", "cap_b_rssi1", "cap_b_rssi2"]
    assert not Soc([], radio=EX).captures


@pytest.mark.parametrize("k", [{}, dict(otrcp=True, zthread=True, net=True, eb=True, aes="aesccm", wdt_feed=True)], ids=["plain", "all"])
def test_soc_elaborates_for_the_example_radio(k):
    s = Soc([1, 2, 3], ram_words=256, radio=EX, **k)
    t = rtlil.convert(s, name="soc", ports=s.ports())
    assert len(s.rx_data) == 3 and "rx_data3" not in t and (not k or len(s.z_data) == 2)


def test_soc_obeys_the_ports_opcodes_and_source_ids(monkeypatch):
    """the control word of the example's opcode starts the core and asks for the report, which leaves under the example's source id;
    another opcode does nothing. The CPU (a Verilog instance) is left out: it takes no part in this"""
    monkeypatch.setattr(soc, "Instance", lambda *a, **k: Module())
    s = Soc([], ram_words=256, radio=EX, aes="aesccm", trng="model")
    got = []

    async def bench(ctx):
        ctx.set(s.ready, 1)
        async def cmd(w):
            ctx.set(s.host_cmd, w); ctx.set(s.host_stb, 1); await ctx.tick(); ctx.set(s.host_stb, 0); await ctx.tick()
        await cmd(0x1D000003); await ctx.tick().repeat(20)
        assert not ctx.get(s.run) and not ctx.get(s.valid)
        await cmd(EX.op_control << 24 | 3)
        for _ in range(200):
            if ctx.get(s.valid): got.append(ctx.get(s.word))
            await ctx.tick()
        assert ctx.get(s.run)

    sim = Simulator(s); sim.add_clock(1e-8); sim.add_testbench(bench); sim.run()
    assert got and {w >> 26 for w in got} == {EX.src_mailbox}, got
