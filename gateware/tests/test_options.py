# SPDX-License-Identifier: MIT
"""What the Soc's options change in the netlist, and what they leave alone."""
import pytest
from amaranth.back import rtlil

from sdrsoc.cores import CORES, module
from sdrsoc.example_radio import EXAMPLE_RADIO as RADIO
from sdrsoc.soc import CmdMerge, Soc


def netlist(**k):
    s = Soc([1, 2, 3], ram_words=256, radio=RADIO, **k)
    return rtlil.convert(s, name="soc", ports=s.ports(), emit_src=False)


def test_the_core_option_changes_the_instance_only():
    d = netlist(); assert netlist(core="stock") == d
    for core in list(CORES)[1:]: assert netlist(core=core).replace(module(core), module("stock")) == d


@pytest.mark.parametrize("k", [{}, dict(net=True), dict(eb=True), dict(aes="aesccm")], ids=str)
def test_nothing_of_page_9_without_the_option(k):
    t = netlist(**k).lower()
    assert "otr" not in t and "smbx" not in t and "srxf" not in t


def test_the_merge_marks_the_cpus_words_for_page_9_only():
    def cm(**k):
        c = CmdMerge(RADIO, **k)
        return rtlil.convert(c, name="m", ports=[c.host_cmd, c.host_stb, c.cpu_cmd, c.cpu_rdy, c.cpu_take, c.out, c.out_stb, c.host_ready, c.host_lost])
    assert "out_cpu" not in cm() and "out_cpu" in cm(tag=True)


def test_network_page_ports_only_when_asked():
    plain, net = Soc(radio=RADIO), Soc(radio=RADIO, net=True)
    assert not any(p is q for p in plain.ports() for q in plain.xio_ports())
    assert all(any(p is q for p in net.ports()) for q in net.xio_ports())
