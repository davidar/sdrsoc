# SPDX-License-Identifier: MIT
"""The Soc with everything on it between a BLE peer, an 802.15.4 neighbour and both hosts (sdrsoc/sim/joint): loading the firmware on every
core, the panic record, and long packets both ways. About a minute for 300 ms of radio time. Whether the firmware's own health
counters agree with what the bench sees takes a host's decoder (joint/run.py --decoder) and is not tested here."""
import json, struct

import pytest

from sdrsoc import soc as S
from sdrsoc.cores import CORES
from sdrsoc.sim import programs
from sdrsoc.sim.joint import matrix, run
from sdrsoc.sim.joint.bench import Bench
from sdrsoc.sim.joint.peer import Hci
from sdrsoc.sim.tools import firmware, symbol

pytestmark = pytest.mark.verilator


@pytest.fixture(scope="module")
def fw(): return firmware("SDRSOC_JOINT_FW")


@pytest.mark.parametrize("core", list(CORES))
def test_firmware_loads_on_a_held_core(core):
    """op_load with the core held, read back through the RAM window; the window is shut while it runs and open again when held.
    a core without the debug plugin: neither the load nor the window needs one, and its debug window answers 0"""
    b = Bench(core)
    try:
        b.load(programs.build("hello"), check=5)
        b.run(b.cyc + 40000)
        assert b.xb("ramrd", 0) is None                             # running: refused
        d = b.xb("dbgrd", 0)
        assert (d == 0) if not CORES[core].debug else (d is not None and not d & 2), d
        w = S.load_firmware(programs.build("hello"))
        assert b.hold_and_read(0, 4) == w[:4]
    finally:
        b.close()


def test_the_matrix_compares_runs_by_scenario(tmp_path):
    """matrix.py --against: the same clocks pass, one clock of difference or a missing run does not"""
    r = {k: 0 for k in matrix.KEY + matrix.SAME} | dict(core="VexRiscv_min_traps", ifs=[[9000, 20, False]], masked_thread=[[300, 1, "f"]], masked_trap=[])
    f = tmp_path / "runs.jsonl"; f.write_text(json.dumps(r) + "\n")
    (old,) = matrix.baseline(f, "min_traps").values()
    assert not matrix.differences(r | dict(masked_thread=[[300, 2, "g"]]), old)
    assert matrix.differences(r | dict(ifs=[[9001, 20, False]]), old) == ["ifs"]
    assert not matrix.baseline(f, "stock")
    with pytest.raises(KeyError): matrix.baseline(f, "no_such_core")


@pytest.mark.parametrize("core", list(CORES))
def test_a_panic_is_reported_and_survives_the_reload(core, fw, tmp_path):
    """an illegal instruction in a command handler: HCI Hardware Error goes out at once, the record can be read from the held core
    without a debug plugin, and the next start of the firmware reports it"""
    a = symbol(fw, "lon_vs_cmd"); img = bytearray(fw.read_bytes()); img[a:a + 2] = b"\0\0"
    bad = tmp_path / "bad.bin"; bad.write_bytes(img)
    b = Bench(core)
    try:
        b.load(bad); h = Hci(b); sent = []
        b.at(b.cyc + 900000, lambda _c: h.cmd(0x0C03))
        b.at(b.cyc + 1200000, lambda c: (sent.append(c), h.cmd(0xFFF5, bytes(12))))
        b.run(b.cyc + 1500000)
        t = [t0 for t0, _t1, p in h.pkts if p == b"\x04\x10\x01\xa1"]
        assert len(t) == 1 and (t[0] - sent[0]) / 120 < 200, h.pkts[-3:]
        magic, _seen, boots, panics, what, cause, pc, _us = b.hold_and_read(256 * 1024 - 64, 8)
        assert (magic, boots, panics, what, cause, pc) == (0x6D675043, 1, 1, 0x70617274, 2, a)
        b.load(fw); h2 = Hci(b); got = []
        b.at(b.cyc + 900000, lambda _c: h2.cmd(0xFFF6, b"\0", got.append)); b.run(b.cyc + 1200000)
        w = struct.unpack("<26I", got[0][5:])
        assert w[20:25] == (2, 1, 0x70617274, 2, a)
    finally:
        b.close()


def scenario(fw, **k):
    res, o = run.scenario("stock", fw, stats=40, **k); o["b"].close(); return res, o


def good_link(res): return res["late"] == 0 and res["encrypted"] and not res["disconnected"] and not res["ctr_reused"] and res["mic_bad"] == 0


@pytest.mark.parametrize("ble", ["peripheral", "central"])
def test_long_encrypted_pdus_both_ways_with_lost_frames(fw, ble):
    """247 octets answered by 247 in time, everything delivered, and no packet counter on air with two different plaintexts although
    15 % of the frames are lost each way and resent; 802.15.4 traffic beside it"""
    res, _ = scenario(fw, ble=ble, enc=True, thread=True, ms=400, big=True, loss=0.15)
    long_ = [clocks for clocks, octets, _late in res["ifs"] if octets > 240]
    assert long_ and max(long_) / 120 < 130 and good_link(res) and min(res["lost"]) > 0
    assert res["ctr_used"] > 10 and res["acl_sent"] - res["peer_rx"] <= 3


def test_251_octets_encrypted_when_the_radio_takes_257_bytes(fw):
    """X_SYS_STATUS [1] = 1: the firmware offers 251 octets (257 bytes with header and MIC) and sends them whole"""
    res, _ = scenario(fw, ble="peripheral", enc=True, thread=True, ms=400, big=True, loss=0.15, bank257=True)
    assert any(octets == 257 for _clocks, octets, _late in res["ifs"]) and good_link(res) and res["acl_sent"] - res["peer_rx"] <= 3


def test_a_window_armed_after_its_end_does_not_stop_the_link(fw):
    """long packets on a plain link. When the mailbox handler ran past the reply window's end before the window was armed, the connection
    event stayed open for a whole turn of the stamp clock: 280 ms without a frame, with this seed from 269.5 ms on"""
    res, o = scenario(fw, ble="peripheral", enc=False, thread=False, ms=400, seed=1, big=True)
    t = [e["clock"] / 120000 for e in o["r"].log]
    assert max(b - a for a, b in zip(t, t[1:])) < 40 and t[-1] > 380 and not res["disconnected"], t[-1]
