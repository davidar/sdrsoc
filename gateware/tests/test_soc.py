# SPDX-License-Identifier: MIT
"""The Soc alone on Verilator (sdrsoc/sim/soc_vsim.py), with the programs of sdrsoc/sim/programs on its core: mailbox, timer, command port,
receive capture, random bits, AES and CCM, the debug bus, and how fast the core answers a received frame."""
import random, struct

import pytest
from amaranth_ble.ccm import SAMPLE_IV as IV, SAMPLE_PDUS as SPEC_PDUS, SAMPLE_SK, ble_nonce, ccm_ref

from sdrsoc import soc as S
from sdrsoc.sim import fwradio as F, programs, soc_vsim
from sdrsoc.sim.fwradio import FIRMWARE_RADIO as P, word
from sdrsoc.sim.soc_vsim import mailbox_words as rx_words, packets

pytestmark = pytest.mark.verilator
CTL_RUN, CTL_REPORT = word(P.op_control, 1), word(P.op_control, 0x82)


def run(cmds, cycles, program="hello", **k): return soc_vsim.run(cmds, cycles, programs.build(program), **k)


def test_hello_echo_and_1khz_ticks():
    cmds = [(20, CTL_RUN)] + [(3000 + 2 * k, w) for k, w in enumerate(rx_words(b"r\x01\x00x"))] + \
           [(4000, CTL_REPORT)]
    words, merged, _ = run(cmds, cycles=400000)
    pk, reps = packets(words)
    assert [p for _, p, _ in pk][:2] == [b"hello", b"er\x01\x00x"]
    assert all(n == len(p) for _, p, n in pk)
    ticks = [(c, struct.unpack("<I", p[1:])[0]) for c, p, _ in pk if p[:1] == b"t"]
    assert [t for _, t in ticks] == [1, 2, 3]
    assert ticks[1][0] - ticks[0][0] == 120000 and ticks[2][0] - ticks[1][0] == 120000      # 1 ms at 120 MHz
    assert [(t, i) for _, t, i, _ in reps] == [(0, k) for k in range(7)] and reps[0][3] & 1  # status: running
    # mailbox counters (indices 3-6): the 4 host bytes accepted and read by the CPU; what it wrote vs sent so far
    v = [r[3] for r in reps]
    assert v[3] == 4 and v[4] == 4 and v[2] == 0 and v[5] >= v[6] and v[6] >= len(b"hello") + 1


def test_not_running_holds_the_core_and_drops_host_bytes():
    cmds = [(100 + 2 * k, w) for k, w in enumerate(rx_words(b"ab"))] + [(1000, CTL_REPORT)]
    words, merged, _ = run(cmds, cycles=20000)
    pk, reps = packets(words)
    assert pk == [] and [r[3] for r in reps] == [0b100, 0, 2, 0, 0, 0, 0]   # not running, TX FIFO empty; 2 dropped


def test_selftest_timer_rng_cmd_spacing_capture_aes_and_debug():
    stage_hi = word(P.op_load, 3 << 22 | 0x0002)           # staging = 0x00020000: debug "set halt"
    stage_lo = word(P.op_load, 1 << 22 | 0x0000)
    cmds = [(20, CTL_RUN), (30000, stage_lo), (30002, stage_hi), (30010, word(P.op_debug, 0x100)),
            (30200, word(P.op_debug))]
    words, merged, eofs = run(cmds, cycles=60000, program="selftest", frames=(2, 20000, 20000))
    pk, reps = packets(words)
    got = {p[:1]: p[1:] for _, p, _ in pk}
    us, sub, now = struct.unpack("<III", got[b"T"])
    assert now == (60 * us + sub) % (1 << 24) and sub < 60
    assert len(got[b"R"]) == 8 and len(set(got[b"R"])) > 4
    # command port: BLE_PUSH3 then two BLE_PUSH1; three free clocks after the PUSH3
    cpu = [(c, w) for c, w in merged if w >> 24 in (F.OP_BLE_PUSH3, F.OP_BLE_PUSH1)]
    assert [w for _, w in cpu] == [word(F.OP_BLE_PUSH3, 0x030201), word(F.OP_BLE_PUSH1, 4), word(F.OP_BLE_PUSH1, 5)] and cpu[1][0] - cpu[0][0] >= 4
    st, pend = struct.unpack("<II", got[b"W"])
    assert st & 3 == 3 and st & 0x20 and pend & (1 << S.IRQ_RX_WFR)
    st, sof, eof, rssi, pend, b0, b1, b2 = struct.unpack("<8I", got[b"X"])
    assert st & 3 == 3 and st & 0x10 and (st >> 8) & 0xFF == 10 and rssi == 0x1234
    assert pend & (1 << S.IRQ_RX_HDR) and pend & (1 << S.IRQ_RX_END)
    assert struct.pack("<III", b0, b1, b2)[:10] == bytes(range(0x41, 0x4B))
    assert (eof - sof) % (1 << 24) == 500                              # 1000 clocks = 500 samples, SOF to EOF
    aid, ast, *ct = struct.unpack("<6I", got[b"A"])                    # AES-128, FIPS-197 appendix C.1
    assert aid == 0x41455331 and ast & 2
    assert struct.pack("<4I", *ct).hex() == "69c4e0d86a7b0430d8cdb78070b4c55a"
    dbg = [(t, v) for _, t, i, v in reps]
    assert dbg[-2:][0][0] == S.REP_DBG_LO and dbg[-1][0] == S.REP_DBG_HI
    assert dbg[-2][1] & 2                                              # haltIt read back after the halt write


def test_a_radio_with_more_captures():
    """two more captures (soc_vsim.CAPTURES) hear their own frames while the BLE one hears its own"""
    words, merged, eofs = run([(20, CTL_RUN)], cycles=90000, program="captures", frames=(3, 20000, 20000), captures=True)
    got = {p[:1]: struct.unpack("<%dI" % (len(p) // 4), p[1:]) for _, p, _ in packets(words)[0]}
    assert got[b"N"] == (2, 2 | 264 << 8, 1 | 8 << 8, 0)
    st, sof, eof, rssi, b0, b1, b2, pend, pend_after = got[b"C"]
    assert st & 3 == 3 and st & 0x10 and S.iface.REG["X_CAP_STATUS"].decode(st)["dropped"] == 0 and (st >> 8) & 0xFF == 12 and rssi == 0x4321
    assert struct.pack("<III", b0, b1, b2) == bytes(range(0x81, 0x8D)) and (eof - sof) % (1 << 24) == 400
    cap = 1 << S.iface.IRQ["X_IRQ_CAP"]
    assert pend & cap and not pend_after & cap and pend & (1 << S.IRQ_RX_END)     # the BLE frame ended while this one was coming in
    st, b0, b1, b2 = got[b"B"]
    assert st & 3 == 3 and (st >> 8) & 0xFF == 10 and struct.pack("<III", b0, b1, b2)[:10] == bytes(range(0x41, 0x4B))
    st, b0, b1, st2, past = got[b"D"]
    assert st & 3 == 3 and not st & 0x10 and (st >> 8) & 0xFF == 8 and st >> 16 == 0 and struct.pack("<II", b0, b1) == bytes(range(0x81, 0x89))
    assert st2 >> 16 == 1 and past == 0


def test_rx_end_to_ble_at_latency():
    """The T_IFS path's fixed cost: receiver EOF -> capture IRQ -> trivial handler -> BLE_AT on the radio's command
    bus (irqlat.c). Five frames; the first pays the I-cache misses."""
    words, merged, eofs = run([(20, CTL_RUN)], cycles=130000, program="irqlat", frames=(5, 5000, 20000))
    ats = [(c, w) for c, w in merged if w >> 24 == F.OP_BLE_AT]
    lat = [a[0] - e for a, e in zip(ats, eofs)]
    print(f"EOF -> BLE_AT clocks: {lat}")
    assert len(lat) == 5 and max(lat[1:]) <= 100 and lat[0] <= 200


def test_ccm_hw_cycles_on_the_core():
    """The NimBLE port's ccm_hw.c (BLE CCM on the AES block, the firmware's AES=hw path) on VexRiscv with the real
    AES block (ccmtime.c): clocks per encrypt and per decrypt + MIC check at 27 / 183 / 251 bytes, first
    (I-cache cold) and second call; the MICs against a reference CCM."""
    words, merged, _ = run([(20, CTL_RUN)], cycles=400000, program="ccmtime")
    pk, _ = packets(words)
    rows = [struct.unpack("<cBBI4sB", p) for _, p, _ in pk if p[:1] == b"c"]
    assert [p for _, p, _ in pk][-1] == b"done", "ccmtime did not finish"
    key, iv = bytes(range(1, 17)), bytes([0xaa, 0xbb, 0xcc, 0xdd, 1, 2, 3, 4])
    nonce = (5).to_bytes(5, "little")[:4] + bytes([0x80]) + iv            # counter 5, direction 1
    out = {}
    for _, ln, kind, clk, mic, r in rows:
        pt = bytes((k * 7 + ln) & 0xFF for k in range(ln))
        assert mic == ccm_ref(key, nonce, 0x02, pt)[1], (ln, kind)
        if kind == 1: assert r == 0, ("MIC check failed", ln)
        out.setdefault((ln, kind), []).append(clk)
    for (ln, kind), c in sorted(out.items()):
        print(f"{'decrypt' if kind else 'encrypt'} {ln:3d} bytes: {c} clocks = {[round(x / 120, 1) for x in c]} us at 120 MHz")
    assert sorted(out) == [(L, k) for L in (27, 183, 251) for k in (0, 1)] and all(len(v) == 2 for v in out.values())
    assert out[(251, 0)][1] < 150 * 120            # one direction of a 251-byte PDU inside T_IFS on a warm cache


def test_port_ccm_engine_spec_vectors_both_ways():
    """The NimBLE port's whole-PDU path (ccm_hw.c soc_ccm_pdu: what ble_phy.c runs when page 7 reads CAPS "CCM1")
    on VexRiscv with Soc(aes="aesccm") (ccmport.c), end to end against the Core spec v5.4 Vol 6 Part C
    section 1 sample data: SK = e(LTK, SKD) through the port's ECB path; LL_DATA1 encrypted on the SoC equals the
    published bytes and decrypts in Python (ccm_ref); LL_DATA2 as published, plus PDUs Python encrypts at 27 / 183 /
    251 bytes, decrypted on the SoC (MIC_OK, plaintext exact); a flipped bit -> MIC_FAIL. SoC-encrypted pattern PDUs
    at 27 / 183 / 251 bytes decrypt in Python. Prints the clocks per soc_ccm_pdu call."""
    sk = SAMPLE_SK
    spec = {n: (c, d, bytes.fromhex(pt), bytes.fromhex(ct)) for n, c, d, pt, ct in SPEC_PDUS}
    rnd = random.Random(5)
    host = [(1, 0, spec["LL_DATA2"][3])]                                # the published LL_DATA2 ciphertext
    want = [spec["LL_DATA2"][2]]
    for ln in (27, 183, 251):
        ctr, d, hdr = rnd.randrange(256), rnd.randrange(2), rnd.choice((0x02, 0x0e, 0x16, 0x03))
        pt = bytes(rnd.randrange(256) for _ in range(ln))
        ct, mic = ccm_ref(sk, ble_nonce(ctr, d, IV), hdr & 0xE3, pt)
        host.append((ctr, d, bytes([hdr, ln + 4]) + ct + mic)); want.append(bytes([hdr, ln]) + pt)
    bad = bytearray(host[2][2]); bad[40] ^= 0x10                         # one ciphertext bit of the 183-byte PDU
    host.append((host[2][0], host[2][1], bytes(bad))); want.append(None)
    msgs = [bytes([c, d]) + p for c, d, p in host] + [b"\xff"]
    cmds, t = [(20, CTL_RUN)], 3000
    for m in msgs:
        cmds += [(t + 2 * k, w) for k, w in enumerate(rx_words(m))]; t += 2 * len(m) + 20
    words, merged, _ = run(cmds, cycles=400000, program="ccmport", aes="aesccm")
    pk = [p for _, p, _ in packets(words)[0]]
    assert pk[-1] == b"done", pk[-1:]
    assert pk[0] == b"P\x01", "the port did not find the CCM engine"
    assert pk[1] == b"K" + sk, ("SK = e(LTK, SKD)", pk[1][1:].hex())
    rows = [(struct.unpack("<BBBII", p[1:12]), p[12:]) for p in pk if p[:1] == b"R"]
    enc = [r for r in rows if r[0][0] == 0]; dec = [r for r in rows if r[0][0] == 1]
    S_ = lambda st: st & 0x1F
    # SoC encrypt -> published bytes -> Python decrypt
    (_, c, d, clk, st), b = enc[0]
    assert (c, d) == (1, 1) and b == spec["LL_DATA1"][3] and S_(st) == 2, (b.hex(), hex(st))   # DONE only
    clocks = {}
    for (_, c, d, clk, st), b in enc[1:]:
        ln = b[1] - 4
        pt, ok = ccm_ref(sk, ble_nonce(c, d, IV), b[0] & 0xE3, b[2:2 + ln], b[2 + ln:])
        assert ok and pt == bytes((k * 7 + ln) & 0xFF for k in range(ln)), ln
        clocks.setdefault(("encrypt", ln), []).append((clk, st >> 16))
    # Python encrypt -> SoC decrypt
    assert len(dec) == len(want)
    for ((_, c, d, clk, st), b), w, h in zip(dec, want, host):
        if w is None:
            assert S_(st) == 2 | 8, ("flipped bit -> MIC_FAIL", hex(st))
            continue
        assert S_(st) == 2 | 4 and b == w, (len(w), hex(st), b.hex())
        clocks.setdefault(("decrypt", len(w) - 2), []).append((clk, st >> 16))
    for (k, ln), c in sorted(clocks.items()):
        print(f"soc_ccm_pdu {k} {ln:3d} bytes: {[x for x, _ in c]} clocks = {[round(x / 120, 1) for x, _ in c]} us "
              f"at 120 MHz, engine {[e for _, e in c]} clocks")
    assert sorted(clocks) == [(k, L) for k in ("decrypt", "encrypt") for L in (27, 183, 251)]
    warm_enc = clocks[("encrypt", 251)][-1][0]
    assert warm_enc + max(x for x, _ in clocks[("decrypt", 251)]) < 60 * 120   # both 251-byte directions < 60 us


def test_trng_dump_framing_counts_and_health():
    """trngdump.c on the simulation model of the ring-oscillator source (trng="model"): packet
    framing, raw words sent vs the firmware's count, restart bursts, SOC_RNG_STAT bits (rings on, raw mode off, no
    health failure, a plausible bias meter), retaken bursts, debiased bytes flowing through SOC_RNG, and the host's
    'D' command setting SOC_RNG_DEC. The entropy itself is a measurement on hardware; the sim rings are a pseudo-random toggle model that keeps running while disabled."""
    cmds = [(20, CTL_RUN)] + [(250000 + 2 * k, w) for k, w in enumerate(rx_words(b"D\x03"))]
    # frequency counter on ring 3, window 2^14 clocks (SOC_RNG_MASK 0x4BFF), then a query: one 'F' packet
    cmds += [(300000 + 2 * k, w) for k, w in enumerate(rx_words(b"M\xff\x4b"))]
    cmds += [(300100 + 2 * k, w) for k, w in enumerate(rx_words(b"Q"))]
    words, merged, _ = run(cmds, cycles=500000, program="trngdump")
    pk, reps = packets(words)
    assert all(n == len(p) for _, p, n in pk)
    kinds = [p[:1] for _, p, _ in pk]
    assert set(kinds) == {b"r", b"R", b"d", b"S", b"F"}, set(kinds)
    fpk = [p for _, p, _ in pk if p[:1] == b"F"]
    assert len(fpk) == 1 and len(fpk[0]) == 9
    fmask, freq = struct.unpack("<II", fpk[0][1:])
    edges = (freq & 0xFFFFFF) * 32                                     # ring 3's rising edges in 16384 clocks
    print(f"F packet: mask {fmask:#x}, freq word {freq:#x} -> ring 3 period {16384 / max(edges, 1):.1f} clocks")
    assert fmask == 0x4BFF and freq >> 31 and 4 < 16384 / edges < 40     # sim rings: half period 1..13 clocks
    nraw, nrestart, stats, vn, raw = 0, 0, [], bytearray(), bytearray()
    for c, p, _ in pk:
        if p[:1] in (b"r", b"R"):
            assert len(p) == 1 + 256
            if p[:1] == b"r": nraw += 1; raw += p[1:]
            else: nrestart += 1
        elif p[:1] == b"F":
            pass
        elif p[:1] == b"d":
            assert len(p) == 1 + 64
            vn += p[1:]
        else:
            assert len(p) == 1 + 32
            st, ones, sent, retries, dec, restarts, settle, mask = struct.unpack("<8I", p[1:])
            assert mask in (0x80FF, 0x4BFF), hex(mask)                  # reset value, or the 'M' below
            assert settle == 0                                          # the dump firmware measures with no discard
            assert sent == 64 * nraw and restarts == nrestart, (sent, nraw, restarts, nrestart)
            assert ones == st >> 16
            stats.append((c, st, sent, retries, dec))
    print(f"bursts {nraw}, restarts {nrestart}, S packets {len(stats)}, debiased bytes {len(vn)}, last S {stats[-1]}")
    print("ones_last per S", [s_[1] >> 16 for s_ in stats], "raw ones", sum(bin(b).count("1") for b in raw) / (8 * len(raw)))
    assert nraw >= 12 and nrestart >= 3 and len(stats) >= 3 and len(vn) >= 64 * 2
    for _, st, _, _, _ in stats:
        assert st & 0b11 == 0, hex(st)                                 # no RCT / APT failure on the sim source
        assert st & 0b100 and not st & 0b1000, hex(st)                 # rings on, raw mode off
        assert not st & 0b1000000, hex(st)                             # not settling (settle 0, rings running)
        assert (st >> 8) & 0xFF <= 64, hex(st)                         # byte FIFO level field in range (depth 64)
    assert [d for c, *_, d in stats if c < 250000] and all(d == 0 for c, *_, d in stats if c < 250000)
    assert stats[-1][4] == 3                                           # 'D' 3 reached SOC_RNG_DEC
    _, st, _, retries, _ = stats[-1]
    assert 0.3 * 65536 < (st >> 16) < 0.7 * 65536, st >> 16            # bias meter latched a balanced block
    assert retries <= nraw, retries                                    # the capture loop keeps up with 1 word / 32 clocks
    ones = sum(bin(b).count("1") for b in raw)
    assert 0.3 < ones / (8 * len(raw)) < 0.7
    assert len(set(vn)) > 64 and 0.4 < sum(bin(b).count("1") for b in vn) / (8 * len(vn)) < 0.6
