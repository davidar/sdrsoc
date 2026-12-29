# SPDX-License-Identifier: MIT
"""One scenario on one core, measured from outside the firmware; one JSON line per run (--json).

    python -m sdrsoc.sim.joint.run CORE FW.bin [--ble central|peripheral|none] [--enc] [--thread] [--ms N] [--slow K]

CORE: a name of ../../../../cores/manifest.json, or a Verilog file. Needs yosys and verilator ($SDRSOC_HDL_BIN or PATH).

central     our side connects to an advertiser (CONNECT_IND at T_IFS), then runs connection events, 15 ms apart
peripheral  a central connects to our advertising, events every 7.5 ms, our side replies at T_IFS
--enc       link encryption from the third event on (LTK given to both sides; AesCcm engine), data length 251
--thread    ot-rcp busy as well: secured frames from a neighbour (20..127 octets, ~70 % of the channel's time free), secured
            STREAM_RAW transmissions one after the other
Traffic on the connection: short writes, 240-byte writes and notifications. All of it from a seeded generator; the same seed
gives different interleavings on different cores (their timing differs). Worst cases of short runs, not bounds.
Results: ifs = received frame's EOF -> BLE_AT on the radio's command bus (limit 17,332 clocks); sched_lead = how early a scheduled
frame (the central's anchor, adverts) was armed; masked = longest stretches with interrupts off and awake (thread code; or in a trap).
"""
import argparse, bisect, hashlib, importlib, json, random, re, statistics, struct, subprocess, time
from pathlib import Path

from . import bench, peer as P

LIMIT = 2 * P.REPLY_D - 4


def symbols(fw):
    elf = Path(fw).with_suffix(".elf")
    if not elf.exists(): return None
    out = subprocess.run(["riscv64-unknown-elf-nm", "-n", str(elf)], capture_output=True, text=True).stdout
    s = [(int(a, 16), n) for a, t, n in (l.split() for l in out.splitlines() if len(l.split()) == 3) if t in "tTwW"]
    k = [a for a, _ in s]
    return lambda pc: s[bisect.bisect(k, pc) - 1][1] if k and pc >= k[0] else hex(pc)


def raw_stats(replies):
    """the firmware's answers undecoded: {"phy" (vendor command 0xFFF2) or "page K" (0xFFF6): hex}"""
    return {k if k == "phy" else f"page {k}": v.hex() for k, v in replies.items()}


def load_decoder(spec):
    """MODULE:FUNCTION -> a function of the replies {"phy": bytes, 0..2: bytes} -> {page name: {field: value}} (the module must be on
    PYTHONPATH). The host that runs the firmware owns such a decoder; this bench does not"""
    mod, fn = spec.split(":"); return getattr(importlib.import_module(mod), fn)


def scenario(core, fw, ble="central", enc=False, thread=False, ms=600, slow=0, seed=1, wdt_feed=False, stats=None, big=True, hook=None, loss=0.0, bank257=False, octets=None, decode=raw_stats):
    """run it; returns (results dict, the live objects). decode: what makes res["fwstat"] of the answers (load_decoder)"""
    rng = random.Random(seed)
    b = bench.Bench(core, slow, wdt_feed, bank257); b.load(fw)
    r = P.Radio(b); r.sync(); r.bank257 = bank257; r.loss, r.lrng = loss, random.Random(seed + 1000)
    b.push(b.cyc + 2, "flags2", P.F.CAP_BASE | 1 << 6 | 1 << 9); b.push(b.cyc + 4, "rxgain", 0x80 | 40)
    b.push(b.cyc + 6, "energy", 24); b.push(b.cyc + 8, "state", 1)
    h = P.Hci(b); th = P.Thread(b, r, rng); t0 = b.cyc; end = t0 + ms * 120000
    st = dict(connected=None, encrypted=None, disconnected=None)
    LONG = (octets or (251 if bank257 else 247)) - 7        # ATT value of the long packets; octets: their length on air, with the ATT and L2CAP headers
    pr = None; dle = [27, 328]                              # what the controller supports: a host asks for no more

    def on_event(c, p):
        if p[:2] == b"\x04\x3e" and p[3] == 1 and p[4] == 0:
            h.handle = p[5] | p[6] << 8 & 0xF00; st["connected"] = c
            h.cmd(0x2022, struct.pack("<3H", h.handle, *dle))
            if enc and ble == "central":
                h.cmd(0x2019, struct.pack("<H", h.handle) + P.RAND + struct.pack("<H", P.EDIV) + P.LTK)
        elif p[:2] == b"\x04\x3e" and p[3] == 5: h.cmd(0x201A, struct.pack("<H", h.handle) + P.LTK)
        elif p[:2] == b"\x04\x08" and p[3] == 0: st["encrypted"] = c
        elif p[:2] == b"\x04\x05": st["disconnected"] = (c, p[6]); h.handle = None
    h.on_event.append(on_event)

    def go(_c):
        h.cmd(0x0C03); h.cmd(0x202F, b"", lambda ret: dle.__setitem__(slice(None), struct.unpack("<2H", ret[1:5]))); h.cmd(0x0C01, b"\xff" * 7 + b"\x3f"); h.cmd(0x2014, P.CHM)
        if ble == "central":
            h.cmd(0x200D, struct.pack("<2H2B", 16, 16, 0, 1) + P.PEER + b"\0" + struct.pack("<6H", 12, 12, 0, 100, 0, 0))
        elif ble == "peripheral":
            h.cmd(0x2005, P.OURS); h.cmd(0x2006, struct.pack("<2H", 32, 32) + b"\0\1\0" + bytes(6) + b"\x07\0"); h.cmd(0x200A, b"\1")
    b.at(t0 + 700000, go)

    def notify(link, n):                                   # data from the peer
        if enc and not link.encrypted_at: return
        if n % 3 == 1 and len(link.q) < 2:
            m = LONG if big and n % 6 == 4 else 20
            link.q.append((2, struct.pack("<HH", m + 3, 4) + b"\x1b\x03\x00" + bytes([n & 255]) * m))
    if ble == "central":
        pr = P.Peripheral(r, rng, notify=notify); pr.start(t0 + 1500000)
    elif ble == "peripheral":
        pr = P.Central(r, rng, encrypt_at=6 if enc else None, write=notify)

    def writes(c):                                         # data from our host
        if st["connected"] and not st["disconnected"] and (not enc or st["encrypted"]):
            h.acl(LONG if big and h.acl_sent % 4 == 3 else 9, h.acl_sent)
        b.at(c + rng.randrange(8, 24) * 120000, writes)
    if ble != "none": b.at(t0 + 3000000, writes)

    if thread:
        up = th.bring_up(t0 + 900000)

        def rx(c):
            th.neighbour(rng.choice((23, 40, 60, 90, 127)))
            b.at(c + rng.randrange(3000, 12000) * 120, rx)

        def tx(c):
            if not th.tx_req or len(th.done) == len(th.tx_req):
                th.done.clear(); th.tx_req.clear()
                th.transmit(rng.choice((30, 60, 90, 127)))
            b.at(c + rng.randrange(4000, 15000) * 120, tx)
        b.at(up + 200000, rx); b.at(up + 400000, tx)
    replies = {}
    if stats:                                              # the firmware's own counters, late in the run (CORESTAT=1 firmware: 0xFFF6)
        def ask(_c):
            h.cmd(0xFFF2, b"", lambda ret: replies.update(phy=ret[1:]))
            for page in range(3): h.cmd(0xFFF6, bytes([page]), lambda ret, page=page: replies.update({page: ret[1:]}))
        b.at(end - stats * 120000, ask)
    if hook: hook(b, h, th, r, t0)
    b.run(end)
    res = dict(core=bench.core_path(core).stem, slow=slow, fw=str(fw), fw_sha=hashlib.sha256(Path(fw).read_bytes()).hexdigest()[:12], ble=ble, **({"bank257": True} if bank257 else {}),
               enc=enc, thread=thread, big=big, ms=ms, seed=seed, **st)
    if stats: res["fwstat"] = decode(replies)
    ifs = [e for e in r.log if e["kind"] == "ifs"]; sch = [e for e in r.log if e["kind"] == "sched"]
    res["ifs"] = [(e["since_eof"], e["len"], bool(e.get("late"))) for e in ifs]
    res["sched_lead"] = [e["lead"] for e in sch if e["pos"] not in (0, 12) or not st["connected"] or e["clock"] < st["connected"]]
    res["late"] = sum(bool(e.get("late")) for e in r.log)
    if pr and pr.link:
        L = pr.link
        res.update(loss=loss, lost=r.lost, ctr_reused=L.reused, ctr_used=len(L.seen), events=len(pr.events), events_ok=sum(bool(e["ok"]) for e in pr.events), mic_bad=L.mic_bad, resent=L.resent, dup=L.dup,
                   peer_rx=len(L.rx_data), acl_sent=h.acl_sent, ctrl=L.rx_ctrl, link_encrypted=bool(L.encrypted_at),
                   to_host=sum(p[0] == 2 for _a, _b, p in h.pkts))
        if ble == "central":
            n = pr.events[-1]["n"] + 1
            res.update(connect_ind_err=pr.connect_err, first_off=pr.first_off, anchor_err=(min(pr.anchors), max(pr.anchors)), events_due=n)
        else: res.update(reply_err=(min(pr.reply_err), max(pr.reply_err)) if pr.reply_err else None)
    if thread:
        res.update(rx_sent=th.sent_rx, rx_fwd=len(th.fwd), rx_lost=len(th.rx_pending), fwd=[(n, a - e, z - e) for n, e, a, z in th.fwd],
                   tx=th.txl, tx_req=len(th.gos), ts_err=(min(th.ts_err), max(th.ts_err)) if th.ts_err else None)
    name = symbols(fw) or hex
    top = lambda t: [(n, c, name(pc)) for c, n, pc, tr in sorted(b.masked, key=lambda m: -m[1]) if tr == t][:8]
    after = lambda x: [m for m in x if m[0] > t0 + 700000]
    b.masked = after(b.masked)
    res["masked_thread"], res["masked_trap"] = top(0), top(1)
    if len(b.idle) > 3: (c0, i0), (c1, i1) = b.idle[2], b.idle[-1]; res["idle"] = round((i1 - i0) / (c1 - c0), 4)
    return res, dict(b=b, h=h, th=th, r=r, pr=pr)


def show(res):
    us = lambda c: round(c / 120, 1)
    v = [x[0] for x in res["ifs"]]
    print(f"== {res['core']} slow={res['slow']} {res['ble']} enc={res['enc']} thread={res['thread']} {res['ms']} ms seed {res['seed']} fw {res['fw_sha']}")
    print("connected", res["connected"], "encrypted", res["encrypted"], "disconnected", res["disconnected"], "late", res["late"])
    if v: print(f"T_IFS arms {len(v)}: EOF -> BLE_AT us mean {us(statistics.mean(v))} max {us(max(v))}, margin {us(LIMIT - max(v))}")
    if res["sched_lead"]: print(f"scheduled arms {len(res['sched_lead'])}: least lead {min(res['sched_lead']) / 60:.1f} us")
    print({k: res[k] for k in ("events", "events_ok", "events_due", "connect_ind_err", "first_off", "anchor_err", "reply_err", "mic_bad", "resent", "dup", "peer_rx",
                               "acl_sent", "to_host", "link_encrypted", "ctrl") if k in res})
    if res["thread"]:
        f = [us(a) for _n, a, _z in res["fwd"]]; z = [us(z) for _n, _a, z in res["fwd"]]; t = [us(x) for _n, x in res["tx"]]
        print(f"802.15.4 in {res['rx_sent']} forwarded {res['rx_fwd']} pending {res['rx_lost']}; frame end -> first Spinel byte us "
              f"median {statistics.median(f) if f else None} max {max(f, default=None)}, last byte max {max(z, default=None)}; tx {res['tx_req']}: request -> GO us "
              f"median {statistics.median(t) if t else None} max {max(t, default=None)}; stamp error us {res['ts_err']}")
    for k in ("masked_thread", "masked_trap"): print(k, "us:", [(us(n), s) for n, _c, s in res[k][:6]])
    print("idle", res.get("idle"), flush=True)
    for k, v in (res.get("fwstat") or {}).items(): print("firmware", k, {a: x for a, x in v.items() if x not in (0, None)} if isinstance(v, dict) else v, flush=True)


def main():
    ap = argparse.ArgumentParser(); ap.add_argument("core"); ap.add_argument("fw")
    ap.add_argument("--ble", default="central", choices=("central", "peripheral", "none")); ap.add_argument("--enc", action="store_true")
    ap.add_argument("--thread", action="store_true"); ap.add_argument("--ms", type=int, default=600); ap.add_argument("--slow", type=int, default=0)
    ap.add_argument("--seed", type=int, default=1); ap.add_argument("--json"); ap.add_argument("--no-big", action="store_true")
    ap.add_argument("--stats", type=int, default=0, help="ask the firmware for its counters this many ms before the end")
    ap.add_argument("--loss", type=float, default=0.0, help="share of a connection's frames lost, each way")
    ap.add_argument("--decoder", type=load_decoder, default=raw_stats, metavar="MODULE:FUNCTION", help="decodes the counters of --stats (default: hex)")
    a = ap.parse_args(); t = time.time()
    res, o = scenario(a.core, a.fw, a.ble, a.enc, a.thread, a.ms, a.slow, a.seed, big=not a.no_big, stats=a.stats, loss=a.loss, decode=a.decoder)
    o["b"].close(); res["wall_s"] = round(time.time() - t); show(res)
    if a.json:
        with open(a.json, "a") as f: f.write(json.dumps(res) + "\n")


if __name__ == "__main__":
    main()
