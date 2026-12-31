# SPDX-License-Identifier: MIT
"""IO page 9 (Soc(otrcp=True)) on Verilator (sdrsoc/sim/otrcp_bench.py): every part of it through programs/otrcp_stub.c, which does on request
what OpenThread's port would do; then the real firmware, NimBLE and OpenThread's RCP in one image, on the same bench."""
import struct

import pytest

from sdrsoc import otrcp_regs as R
from sdrsoc.sim import fwradio as F, hdlc, otrcp_bench as B
from sdrsoc.sim.fwradio import FIRMWARE_RADIO as P, word
from sdrsoc.sim.tools import firmware, symbol

pytestmark = pytest.mark.verilator
BOOT = 3000                    # clocks: the stub has sent its "OT" banner well before this
SENT = lambda seq, st=0: F.SRC_MAC << 26 | 2 << 24 | st << 16 | seq << 8         # the radio's result for a transmission


def rd(a):
    return b"R" + struct.pack("<I", a)


def wr(a, v):
    return b"W" + struct.pack("<II", a, v)


def u32(b, k=0):
    return struct.unpack_from("<I", b, k)[0]


def script(reqs, extra=(), start=BOOT, spacing=1500, cycles=None):
    """Requests one every `spacing` clocks from `start`; returns (replies after the banner, run result)."""
    stim = list(extra)
    for k, p in enumerate(reqs):
        stim += B.req(start + k * spacing, p)
    r = B.run(stim, cycles or start + spacing * (len(reqs) + 1))
    rep = B.replies(r)
    assert rep[0][:2] == b"OT" and u32(rep[0], 2) == R.OTR_ID_VALUE and u32(rep[0], 6) == R.caps_value(P.zigbee_slots), rep[0]
    return rep[1:], r


def test_spinel_mailbox_and_identity():
    """Second mailbox: banner + register reads answered as datagrams, EOP counts right; X_OTR_CTRL RW;
    the IRQ bits widen to 32 (bit 18 SMBX RX is level and visible in PEND while a request waits)."""
    rep, r = script([rd(R.MAP["X_OTR_ID"]), wr(R.MAP["X_OTR_CTRL"], 3), rd(R.MAP["X_OTR_CTRL"]),
                        rd(0x0004), wr(0x0004, 0xFFFFFFFF), rd(0x0004), rd(R.MAP["X_SMBX_RX_DROPPED"])])
    assert rep[0] == b"r" + struct.pack("<I", R.OTR_ID_VALUE)
    assert rep[1] == b"w" and u32(rep[2], 1) == 3
    assert u32(rep[3], 1) == 0 and u32(rep[5], 1) == 0x003FFFFF         # SOC_IRQ_EN: 16 + 6 bits implemented
    assert u32(rep[6], 1) == 0
    assert all(w >> 26 == P.src_rcp_mailbox for _c, w in r["words"])


def test_rx_capture_frames_in_order():
    """Receive capture: two frames on the selected slot (one with AR, ACK scheduled with FP), one on another slot (ignored),
    one with a bad FCS (dropped unless kept): the core reads descriptor, SOF stamp, microseconds and bytes."""
    f1 = bytes([0x41, 0x88, 0x10, 0x34, 0x12, 0xff, 0xff, 0x01, 0x20, 0x12, 0x34])
    f2 = bytes([0x61, 0xdc, 0x22]) + bytes(range(40)) + b"\xaa\xbb"
    t0 = BOOT
    stim = [(t0 - 500, "cmd", 0, 0)]
    stim += B.frame(t0 + 200, 2, f1, rssi=33)
    stim += B.frame(t0 + 1000, 5, b"\x01\x02\x03\x04\x05", rssi=50)     # other slot
    stim += B.frame(t0 + 2000, 2, f2, rssi=77, ar=True)
    eof2 = t0 + 2000 + 8 * (len(f2) + 1)
    stim += [(eof2 + 2, "ack", 2, 1)]                                     # ACK timer takes it, FP set
    stim += B.frame(t0 + 2500, 2, b"\x02\x00\x07\x11\x22", crc=False)
    rep, r = script([wr(R.MAP["X_OTR_RX_CTRL"], R.RXC_ENABLE | (2 << R.RXC_SLOT_SHIFT)),
                        rd(R.MAP["X_OTR_RX_STAT"]), b"F", b"F", b"F", rd(R.MAP["X_OTR_RX_STAT"])],
                    extra=stim[1:], start=t0 - 1400, spacing=1500)
    # request 0 (enable) at t0 - 1400; request 1 (STAT) at t0 + 100: nothing yet
    assert u32(rep[1], 1) & R.RXS_READY == 0
    a, b, c = rep[2], rep[3], rep[4]
    for rr, psdu, rssi, ar, fp in ((a, f1, 33, False, False), (b, f2, 77, True, True)):
        d = R.decode_desc(u32(rr, 1))
        assert d["length"] == len(psdu) and d["fcs_ok"] and d["rssi"] == rssi and d["slot"] == 2, d
        assert d["ar"] == ar and d["acked"] == ar and d["ack_fp"] == fp, d
        assert rr[13:] == psdu
    sof_a, sof_b = u32(a, 5), u32(b, 5)
    assert sof_b - sof_a == 1800 // 2                                     # now counts every second clock
    us_a, us_b = u32(a, 9), u32(b, 9)
    assert abs((us_b - us_a) - 1800 / 120) <= 1
    assert u32(c, 1) == 0 and len(c) == 13                                # third F: nothing (bad FCS dropped)
    assert u32(rep[5], 1) & 0xFFFF == 0                                   # nothing counted as ring-full drop


def test_event_fifo_energy_and_lo():
    """Event FIFO: transmit results and Thread events copied (only with events on), other sources not; energy live / peak /
    clear; the LO-away bit from the host (op_rcp_control) and from the gateware, sticky moved bit and its IRQ."""
    t = BOOT
    w60 = SENT(0x2A)
    w47 = (P.src_mac_events[1] << 26) | (3 << 24) | 0x123456
    stim = [(t + 100, "mac", 0, w60),                                     # before events on: not copied
            (t + 2000, "mac", 0, w60), (t + 2010, "mac", 0, (2 << 26) | 0x111), (t + 2020, "mac", 0, w47),
            (t + 3000, "energy", 3, 90), (t + 3200, "energy", 3, 20), (t + 3200, "energy", 9, 7),
            (t + 9000, "cmd", 0, R.otr_ctl_word(P, away=True)), (t + 12000, "state", 0, 1 | 4),
            (t + 15000, "cmd", 0, R.otr_ctl_word(P, away=False))]
    rep, r = script([wr(R.MAP["X_OTR_CTRL"], R.CTRL_EVENTS), b"E", b"E", b"E", rd(R.MAP["X_OTR_EV_STAT"]),
                        rd(R.MAP["X_OTR_ED_LIVE0"]), rd(R.MAP["X_OTR_ED_PEAK0"]), wr(R.MAP["X_OTR_ED_CLR"], 1 << 3),
                        rd(R.MAP["X_OTR_ED_PEAK0"]), rd(R.MAP["X_OTR_ED_LIVE2"]),
                        rd(R.MAP["X_OTR_LO"]), rd(R.MAP["X_OTR_LO"]), wr(R.MAP["X_OTR_LO"], 2), rd(R.MAP["X_OTR_LO"]),
                        rd(0x0000)],
                    extra=stim, start=t + 1000, spacing=1000, cycles=t + 20000)
    assert u32(rep[1], 1) == w60 and u32(rep[2], 1) == w47 and u32(rep[3], 1) == 0
    assert u32(rep[4], 1) == 0
    assert (u32(rep[5], 1) >> 24) == 20 and (u32(rep[6], 1) >> 24) == 90
    assert (u32(rep[8], 1) >> 24) == 20                                   # cleared, then tracks the live 20
    assert (u32(rep[9], 1) >> 8) & 0xFF == 7                              # slot 9 = word 2 byte 1
    lo1, lo2 = u32(rep[10], 1), u32(rep[11], 1)                           # at t+11000: host away; t+12000: + hw
    assert lo1 == R.LO_AWAY | R.LO_MOVED | R.LO_HOST
    assert lo2 == R.LO_AWAY | R.LO_MOVED | R.LO_HOST | R.LO_HW
    assert u32(rep[13], 1) == R.LO_AWAY | R.LO_HOST | R.LO_HW             # sticky cleared, still away
    assert u32(rep[14], 1) & (1 << R.X_IRQ_OTR_LO)                         # latched IRQ 20 (never acked)
    assert r["stat"] & 0b1100 == 0b1000                                   # end: host bit off, hw still away


def test_rx_gain_register():
    """X_OTR_RXGAIN reads Soc.gain_index as given: 0 before
    anything, [31] valid + [6:0] index, and the index without [31] while the radio holds it invalid (its receiver in an AGC)."""
    t = BOOT
    stim = [(t + 1500, "rxgain", 0, 0x80 | 46), (t + 2500, "rxgain", 0, 0x80 | 34), (t + 3500, "rxgain", 0, 34)]
    rep, _r = script([rd(R.MAP["X_OTR_RXGAIN"])] * 4, extra=stim, start=t + 1000, spacing=1000, cycles=t + 6000)
    assert [u32(x, 1) for x in rep] == [0, R.RXGAIN_VALID | 46, R.RXGAIN_VALID | 34, 34]


def test_flags2_register():
    """X_OTR_FLAGS2 reads Soc.capabilities as given: 0
    (hardware built before the register reads the same), then the word of a radio with the folded receiver, [16] set."""
    t = BOOT
    w = F.FLAGS2_ZFOLD | F.CAP_BASE | 0x10B
    stim = [(t + 1500, "flags2", 0, w)]
    rep, _r = script([rd(R.MAP["X_OTR_FLAGS2"])] * 2, extra=stim, start=t + 1000, spacing=1000, cycles=t + 4000)
    assert [u32(x, 1) for x in rep] == [0, w]


def test_tx_owner_rule_and_guard():
    """Transmit owner: the core claims the buffer, its PUSH3/PUSH/GO pass, a host PUSH and GO in the middle are refused (one
    otr_refused_go strobe), the core's frame waits for its result from the event FIFO, then releases; a core GO
    without ownership is refused; a claim with a host frame in the buffer (buf_idle low) is refused; the host-word
    guard drops CFG 0-12 / 24-31, SRC_* and the Thread block's words but passes CFG 13-23, EN, TX_RESET; lapse after 2^20 idle clocks
    is checked by test_owner_lapse."""
    t = BOOT
    mpdu = bytes([0x41, 0x88, 0x07, 0x34, 0x12, 0x01, 0x20, 0x12, 0x34])
    res = SENT(7)
    stim = [(t + 1000 + 600, "cmd", 0, word(F.OP_PUSH, 0x55)), (t + 1000 + 620, "cmd", 0, word(F.OP_GO, 2)),   # host, while owned
            (t + 1000 + 900, "mac", 0, res)]
    host_guard = [word(F.OP_CFG, 0x000001), word(F.OP_CFG, 0x0D0002), word(F.OP_CFG, 0x180003), word(F.OP_SRC_SHORT), word(P.guard_op_ranges[0][0] + 3),
                  word(F.OP_EN, 0x000102), word(F.OP_TX_RESET, 1), word(F.OP_CFG, 0x170004)]
    stim += [(t + 4400 + 10 * k, "cmd", 0, w) for k, w in enumerate(host_guard)]
    stim += [(t + 2900, "state", 0, 0), (t + 3500, "state", 0, 1)]       # host frame in the buffer at the 2nd claim
    rep, r = script([wr(R.MAP["X_OTR_CTRL"], R.CTRL_EVENTS), b"T" + bytes([2, len(mpdu)]) + mpdu,
                        b"C" + struct.pack("<I", word(F.OP_GO, 3)), b"T" + bytes([4, 1, 0x99]),
                        wr(R.MAP["X_OTR_CTRL"], R.CTRL_EVENTS | R.CTRL_RCP_ACTIVE),
                        rd(R.MAP["X_OTR_TX_REFUSED"]), rd(R.MAP["X_OTR_TX_OWN"])],
                    extra=stim, start=t, spacing=1000, cycles=t + 9000)
    own, w = u32(rep[1], 1), u32(rep[1], 5)
    assert own & R.OWN_OWNED and w == res
    fr = bytes([len(mpdu) + 2]) + mpdu
    mine = lambda x: x >> 24 not in (P.op_rcp_mailbox, P.op_control)                # the requests' own words pass too
    core = [x for c, x in r["cmds"] if t + 1000 <= c < t + 2000 and mine(x)]
    exp = [word(F.OP_PUSH3, fr[k]) | fr[k + 1] << 8 | fr[k + 2] << 16 for k in range(0, 9, 3)] + [word(F.OP_PUSH, fr[9]), word(F.OP_GO, 2)]
    assert core == exp, [hex(x) for x in core]                            # host PUSH / GO not among them
    assert len(r["gos"]) == 1 and t + 1600 < r["gos"][0] < t + 1700, r["gos"]
    assert not any(x == word(F.OP_GO, 3) for _c, x in r["cmds"])                    # the core's GO without ownership
    assert u32(rep[3], 1) & R.OWN_REFUSED and not u32(rep[3], 1) & R.OWN_OWNED and u32(rep[3], 5) == 0
    passed = [x for c, x in r["cmds"] if t + 4400 <= c < t + 5000 and mine(x)]
    assert passed == [w for w in host_guard if not R.guarded(P, w)], [hex(x) for x in passed]
    ref = u32(rep[5], 1)
    assert ref & 0xFFFF == 2 + sum(R.guarded(P, w) for w in host_guard) and ref >> 16 == 1
    assert r["stat"] & 3 == 2 and (r["stat"] >> 16) == ref & 0xFFFF       # the host's view: guard on, not owned


def test_owner_lapse():
    """Idle ownership lapses after 2^20 clocks (8.7 ms at 120 MHz): IRQ 21 latched, TX_OWN [15:8] counts; a host's
    OTC_RELEASE also lapses it."""
    t = BOOT
    lim = 1 << R.OWN_IDLE_LIMIT_LOG2
    rep, r = script([wr(R.MAP["X_OTR_TX_OWN"], 1), rd(R.MAP["X_OTR_TX_OWN"])], start=t, spacing=1000,
                    cycles=t + 2000)
    assert u32(rep[1], 1) & R.OWN_OWNED
    stim = [(t + 2200, "cmd", 0, R.otr_ctl_word(P, release=True))]
    rep, r = script([wr(R.MAP["X_OTR_TX_OWN"], 1), rd(R.MAP["X_OTR_TX_OWN"]), rd(R.MAP["X_OTR_TX_OWN"]),
                        wr(R.MAP["X_OTR_TX_OWN"], 1), rd(0x0000)],
                    extra=stim, start=t, spacing=1500, cycles=t + 8000)
    a, b = u32(rep[1], 1), u32(rep[2], 1)
    assert a & R.OWN_OWNED and not b & R.OWN_OWNED and (b >> 8) & 0xFF == 1
    assert u32(rep[4], 1) & (1 << R.X_IRQ_OTR_LAPSE)
    rep, r = script([wr(R.MAP["X_OTR_TX_OWN"], 1), rd(R.MAP["X_OTR_TX_OWN"])], start=t,
                    spacing=lim + 4000, cycles=t + 2 * lim + 9000)
    assert not u32(rep[1], 1) & R.OWN_OWNED and (u32(rep[1], 1) >> 8) & 0xFF == 1


def test_free_running_clock():
    """CLK_LO / HI / NOW: microseconds from the 120 MHz clock, the pair with `now`, running flag."""
    t = BOOT
    rep, r = script([rd(R.MAP["X_OTR_CLK_LO"]), rd(R.MAP["X_OTR_CLK_NOW"]), rd(R.MAP["X_OTR_CLK_LO"]),
                        rd(R.MAP["X_OTR_CLK_HI"])], start=t, spacing=1200)
    c0, n0, c1 = u32(rep[0], 1), u32(rep[1], 1), u32(rep[2], 1)
    assert abs((c1 - c0) - 2400 / 120) <= 2
    assert n0 & R.CLKN_RUNNING and abs((n0 & 0xFFFFFF) / 30 - c0) < 50     # now = clocks / 2, us = clocks / 120
    assert u32(rep[3], 1) == 0


def test_ot_rcp_firmware_on_the_gateware():
    """The firmware starts: otrcp_init accepts ID / CAPS / contract version and sets RCP active (OTR_STAT
    [1]); the Spinel RESET notification comes out unasked; a PROP_VALUE_GET PROTOCOL_VERSION sent as
    op_rcp_mailbox words is answered (PROP_VALUE_IS 4.3), HDLC FCS good, datagram counts right."""
    fw = firmware("SDRSOC_OTRCP_FW")
    stim = B.req(200000, hdlc.frame(bytes([0x81, 0x02, 0x01])))
    r = B.run(stim, 400000, firmware=fw)
    assert r["stat"] & 0b11 == 0b10
    dg = B.replies(r)
    got = [f for d in dg for f in hdlc.unframe(d)]
    assert got[0] == bytes([0x80, 0x06, 0x00, 0x70])                  # LAST_STATUS = RESET_POWER_ON (112), IID 0
    assert bytes([0x81, 0x06, 0x01, 0x04, 0x03]) in got                 # PROTOCOL_VERSION 4.3, TID 1


def test_ot_rcp_cal_firmware_follows_the_live_gain():
    """The firmware's receive calibration (src/rxcal.c) reads
    X_OTR_RXGAIN: PROP_VALUE_GET PHY_RX_SENSITIVITY (0x27) answers the default -68 dBm while the register is invalid
    and still -68 dBm as the gain index moves 46 -> 34: the sensitivity and
    the noise floor are referred to the input, constant over the gain. That the register reaches the scale of energy and RSSI is
    checked by firmware/test/otrcp_native.py cal."""
    fw = firmware("SDRSOC_OTRCP_FW")
    get = lambda tid: hdlc.frame(bytes([0x80 | tid, 0x02, 0x27]))
    stim = (B.req(200000, get(1)) + [(230000, "rxgain", 0, 0x80 | 46)] + B.req(260000, get(2))
            + [(290000, "rxgain", 0, 0x80 | 34)] + B.req(320000, get(3)))
    r = B.run(stim, 400000, firmware=fw)
    frames = [f for d in B.replies(r) for f in hdlc.unframe(d)]
    sens = {f[0] & 0x0F: struct.unpack("b", f[3:4])[0] for f in frames
            if len(f) == 4 and f[1] == 0x06 and f[2] == 0x27}
    assert sens == {1: -68, 2: -68, 3: -68}, frames


def _stream_raw_timestamps(frames):
    """Spinel PROP_VALUE_IS STREAM_RAW (0x71) notifications -> [mTimestamp (us)]: frame (u16 length + bytes), RSSI,
    noise floor, flags (u16), then the metadata struct (u16 length, channel, LQI, u64 timestamp)."""
    out = []
    for f in frames:
        if len(f) > 3 and f[1] == 0x06 and f[2] == 0x71:
            n = struct.unpack_from("<H", f, 3)[0]
            k = 5 + n + 4                       # the metadata struct's length field
            out.append(struct.unpack_from("<Q", f, k + 4)[0])
    return out


def test_ot_rcp_firmware_takes_the_sof_latency_from_flags2():
    """The time of a received frame: the same broadcast frame at the same clock on a radio without and with capability bit [16] (X_OTR_FLAGS2 driven by the
    bench before the firmware boots). The firmware forwards it (STREAM_RAW) with mTimestamp = SOF instant - the image's
    SOF latency: 2052 samples (34.2 us) unfolded, 2317 (38.6 us) folded, so the folded stamp is 4-5 us earlier and
    each lands on the bench's own SOF clock (120 MHz cycles / 120) minus that latency. It may be early by up to 2.5 us: it is rounded
    down to a microsecond, the firmware reads two microsecond counters whose steps do not coincide, which can cost another one, and
    the sample clock starts a few clocks after the bench's count."""
    fw = firmware("SDRSOC_OTRCP_FW")
    psdu = bytes([0x41, 0x08, 0x33, 0xFF, 0xFF, 0xFF, 0xFF, 0x01, 0x02, 0x03])
    psdu += hdlc.psdu_fcs(psdu)
    t_sof = 260000
    got = {}
    for name, cap in (("chan", F.CAP_BASE), ("zfold", F.CAP_BASE | F.FLAGS2_ZFOLD)):
        stim = ([(100, "flags2", 0, cap)] + B.req(200000, hdlc.frame(bytes([0x81, 0x03, 0x20, 0x01])))   # PHY_ENABLED = 1
                + B.frame(t_sof, 0, psdu, rssi=60))                                                     # channel 11
        r = B.run(stim, 400000, firmware=fw)
        frames = [f for d in B.replies(r) for f in hdlc.unframe(d)]
        ts = _stream_raw_timestamps(frames)
        assert len(ts) == 1, (name, frames)
        got[name] = ts[0]
    lat = {"chan": F.SOF_LATENCY_CHAN, "zfold": F.SOF_LATENCY_ZFOLD}
    for name, ts in got.items():
        want = t_sof / 120 - lat[name] / 60
        assert -2.5 <= ts - want <= 0.5, (name, ts, want, got)
    assert got["chan"] - got["zfold"] in (4, 5), got


def test_ot_rcp_firmware_acknowledges_from_the_receive_interrupt():
    """A SWACK=1 firmware on a radio that shows the Thread block: a 2006 data frame with AR for our short address is
    answered by the receive interrupt through the timed transmitter (CLEAR, the PHR and the 3 bytes, the slot, the
    time), armed for 192 us after the frame's last symbol as counted from the SOF stamp, and the frame is forwarded
    with "acknowledged with Frame Pending" (the source-match table is off). Prints how long after the EOF the core
    had armed it: on air that has to be under 192 us."""
    fw = firmware("SDRSOC_OTRCP_SWACK_FW")
    sp = lambda tid, *b: hdlc.frame(bytes([0x80 | tid, *b]))
    t0, step = 200000, 30000
    reqs = [sp(1, 0x03, 0x20, 0x01),                    # PHY_ENABLED
            sp(2, 0x03, 0x36, 0x34, 0x12),              # MAC_15_4_PANID 0x1234
            sp(3, 0x03, 0x35, 0x21, 0x43),              # MAC_15_4_SADDR 0x4321
            sp(4, 0x03, 0x21, 11),                      # PHY_CHAN 11 (slot 0)
            sp(5, 0x03, 0x37, 0x01)]                    # MAC_RAW_STREAM_ENABLED
    psdu = struct.pack("<HBHHH", 0x8861, 33, 0x1234, 0x4321, 0x5400) + bytes(20)
    psdu += hdlc.psdu_fcs(psdu)
    t_sof = t0 + step * (len(reqs) + 1)
    stim = B.frame(t_sof, 0, psdu, rssi=60, ar=True)
    t_eof = stim[-1][0]
    for k, q in enumerate(reqs):
        stim += B.req(t0 + step * k, q)
    r = B.run(stim, t_sof + 120000, firmware=fw, zthread=True)
    zt = [(c, w) for c, w in r["cmds"] if w >> 24 in (0x58, 0x59, 0x5A) and c > t_sof]
    ops = [w >> 24 for _c, w in zt]
    assert ops == [0x5A, 0x58, 0x58, 0x5A, 0x59], [hex(w) for _c, w in zt]
    assert zt[0][1] & 0x20000 and zt[3][1] & 0x30F == 0, [hex(w) for _c, w in zt]      # CLEAR; slot 0, no CCA, no ACK wait
    sent = b"".join(struct.pack("<I", w)[:3] for _c, w in zt[1:3])
    assert sent[:4] == bytes([5, 0x12, 0x00, 33]), sent.hex()                          # PHR, FC with Frame Pending, seq
    # the time: SOF stamp (the bench's sample count, a stamp every second clock) - the latency, PHR + PSDU, 192 us, the
    # transmitter's own latency; the bench's count starts a few clocks after its clock 0
    want = t_sof // 2 - F.SOF_LATENCY_CHAN + (len(psdu) + 1) * 1920 + 192 * 60 - 6
    got = zt[4][1] & 0xFFFFFF
    assert -8 <= got - want <= 0, (got, want)
    frames = [f for d in B.replies(r) for f in hdlc.unframe(d)]
    raw = [f for f in frames if len(f) > 3 and f[1] == 0x06 and f[2] == 0x71]
    assert len(raw) == 1 and psdu in raw[0], frames
    k = raw[0].index(psdu) + len(psdu)
    assert struct.unpack_from("<H", raw[0], k + 2)[0] & 0x10, raw[0].hex()             # SPINEL_MD_FLAG_ACKED_FP
    print("armed %d clocks = %.1f us after the EOF" % (zt[4][0] - t_eof, (zt[4][0] - t_eof) / 120))


PAINT = 0xA5C3_5A3C


def test_ot_rcp_stack_high_water_mark(tmp_path):
    """How much of its stack the firmware uses: the 4 KB stack (soc.ld STACK_SIZE) painted in the RAM image,
    a workload through OpenThread's deepest paths (Spinel requests, MAC keys, two secured STREAM_RAW transmissions:
    CCM* in SubMac, received frames with the receive interrupt over the joint loop), then the RAM read back: the lowest
    word no longer the paint is the high-water mark. The ISS bench (make otrcp-bench) gives the OpenThread paths alone
    (1168 bytes deepest), the static call graph the deepest BLE interrupt (624 bytes incl. the 64-byte trap frame)."""
    fw = firmware("SDRSOC_OTRCP_FW"); image = fw.read_bytes()
    top, bss_end = symbol(fw, "__stack_top"), symbol(fw, "__bss_end")
    size = 4096                                                      # soc.ld STACK_SIZE
    bottom = top - size
    assert bottom >= bss_end
    words = list(struct.unpack(f"<{len(image) // 4}I", image[:len(image) // 4 * 4]))
    words += [0] * (bottom // 4 - len(words)) + [PAINT] * (size // 4)
    painted = tmp_path / "painted.hex"
    painted.write_text("".join(f"{w:08x}\n" for w in words))

    def sp(tid, cmd, prop, payload=b""):
        return hdlc.frame(bytes([0x80 | tid, cmd, *([prop] if prop < 0x80 else [0x80 | (prop & 0x7F), prop >> 7])]) + payload)

    keys = b"".join(struct.pack("<H", 16) + bytes([k]) * 16 for k in (1, 2, 3))
    reqs = [sp(1, 3, 0x20, b"\x01"), sp(2, 3, 0x36, struct.pack("<H", 0x1234)), sp(3, 3, 0x21, b"\x0b"),
            sp(4, 3, 0x37, b"\x01"), sp(5, 3, 0x34, bytes(range(1, 9))), sp(6, 3, 0x800, bytes([8, 1]) + keys),
            sp(7, 3, 0x801, struct.pack("<I", 100))]
    for tid, n in ((8, 60), (9, 127)):
        mhr = struct.pack("<HBHHH", 0x9849, tid, 0x1234, 0x2001, 0x2002) + bytes([0x0D, 0, 0, 0, 0, 1])
        psdu = mhr + bytes(n - 2 - len(mhr)) + bytes(2)
        reqs.append(sp(tid, 3, 0x71, struct.pack("<H", n) + psdu + bytes([11, 4, 3, 1, 0, 0, 0]) + bytes(8)
                       + bytes([11, 0x7F])))
    # one transmission at a time, as a host does (OpenThread's SubMac accepts a second STREAM_RAW while the first is
    # in flight and redoes CCM* over the shared buffer); the bench has no transmitter, so each GO is answered by a
    # SENT result for its sequence number, offered every 5000 clocks over the window the GO can fall in
    # (before the GO they are strays the firmware ignores, after the first match likewise)
    stim, t = [], 200000
    for p in reqs[:-2]:
        stim += B.req(t, p); t += 40000
    stim += B.req(t, reqs[-2])                                       # tid 8: 60 bytes, CCM* ~60k clocks
    stim += [(t + 40000 + 5000 * k, "mac", 0, SENT(8, 3)) for k in range(24)]
    t += 170000
    stim += B.req(t, reqs[-1])                                       # tid 9: 127 bytes, its CCM* while frames arrive
    stim += [(t + 80000 + 5000 * k, "mac", 0, SENT(9, 3)) for k in range(40)]
    for k, n in enumerate((20, 60, 127)):                            # broadcast frames on channel 11 (slot 0): the
        body = bytes([0x41, 0x08, 0x40 + k, 0x34, 0x12, 0xFF, 0xFF, 0x01, 0x02]) + bytes(n - 11)
        stim += B.frame(t + 20000 * (k + 1), 0, body + hdlc.psdu_fcs(body), rssi=60)   # receive IRQ over CCM*
    r = B.run(stim, t + 320000, firmware=painted, dump=True)
    ram = r["ram"]
    used = next((top - (bottom + 4 * k) for k in range(size // 4) if ram[bottom // 4 + k] != PAINT), 0)
    print(f"stack high-water mark: {used} of {size} bytes")
    frames = [f for dg in B.replies(r) for f in hdlc.unframe(dg)]
    rx = [f for f in frames if len(f) > 5 and f[0] == 0x80 and f[1] == 0x06 and f[2] == 0x71]
    assert [f[5:5 + struct.unpack_from("<H", f, 3)[0]][2] for f in rx] == [0x40, 0x41, 0x42], frames   # all three, in order
    done = {f[0] & 0x0F: f[3] for f in frames if len(f) > 3 and f[0] in (0x88, 0x89) and f[1] == 0x06 and f[2] == 0x00}
    assert done == {8: 0, 9: 0}, frames                              # both transmissions done, LAST_STATUS OK
    assert ram[bottom // 4] == PAINT and 512 < used <= size - 1024, used   # never near the bottom: >= 1 KB spare
