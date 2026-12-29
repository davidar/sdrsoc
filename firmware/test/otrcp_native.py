# SPDX-License-Identifier: MIT
"""OpenThread's own host program, ot-cli, against its RCP in the native build of the firmware (`make native-otrcp`), over
`spinel+hdlc+forkpty://` or a pty, without `skip-rcp-compatibility-check`:

  handshake   one firmware: rcp version, state, a frame transmitted onto the model's air, energy scan
  attach      two firmwares on the model's air (UDP loopback) with an ot-cli each: node 0 forms a network and becomes leader, node 1
              joins with the same dataset and gets to child, then router; ping between them
  faults      one firmware with the model's fault knobs (claims refused, results lost, LO away): counters
  replay      one firmware fed an 802.15.4 capture (pcap, link type 195) on channel 13: the counters see the frames, none is printed
  cal         the receive calibration (include/sdrsoc/rxcal.h): (1) the gateware's gain register (SOC_Z_RXGAIN in the model) moves
              from 40 to 46 while the firmware runs: the energy scan and a received beacon's RSSI go down by 6 dB, the sensitivity
              stays; (2) what the host sends (vendor command 0xFFF4) moves them by its zoff and sets the sensitivity
  stamp       a received frame's time on a radio with and without the folded 802.15.4 receiver (SOC_Z_FLAGS2 in the model): the
              model stamps each frame the receiver's latency after the end of its SFD, and the firmware has to take the same
              latency off again, exactly, on the core's timer. (On the radio clock the model's two readings are real time apart,
              so that value is only shown; gateware/tests/test_otrcp.py checks it on the core.)
  interop     an ot-cli built with OT_DIAGNOSTIC runs `diag start`, `diag rcpcaps srcmatchtable` (8 of each kind), `diag rcpcaps spinel`
              (PHY_CHAN_MAX_POWER OK), `diag channel`, `power`, `stats` and `stop`, then forms a network and has to become leader.
              --url: another RCP to compare with, e.g. OpenThread's own through forkpty

    python3 test/otrcp_native.py attach --cli .../src/posix/ot-cli [--fw build/native-ot/nimble-otrcp]

ot-cli comes from OpenThread's posix build (ext/openthread, script/cmake-build posix). cal, stamp and interop check, and exit with 1 if
something is wrong. Logs, and the pcap of what was sent, go to a directory whose name is printed.
"""
import argparse, collections, os, queue, re, struct, subprocess, sys, tempfile, threading, time
from pathlib import Path

FIRMWARE = Path(__file__).resolve().parents[1]
NATIVE = FIRMWARE / "build/native-ot/nimble-otrcp"
SRC_MATCH = 8                                     # the source-match table's size, for each kind of address


def header(fw):
    """the numbers of the otrcp_regs.h that the build of `fw` generated"""
    return {n: int(v, 16) for n, v in re.findall(r"^#define SOC_OTR_(\w+)\s+0x([0-9A-F]+)u", (Path(fw).resolve().parents[1] / "gen/otrcp_regs.h").read_text(), re.M)}


class Node:
    """One ot-cli process with its firmware forked on a pty (the firmware's env set through /usr/bin/env), or, with
    url, attached to a firmware started elsewhere."""
    def __init__(self, name, work, fw, cli, env, url=None):
        self.name, self.lines = name, queue.Queue()
        d = os.path.join(work, name); os.makedirs(d, exist_ok=True)
        args = "".join("&forkpty-arg=%s=%s" % kv for kv in sorted(env.items()))
        url = url or "spinel+hdlc+forkpty:///usr/bin/env?forkpty-arg=SOC_SPINEL=stdio&forkpty-arg=SOC_LOG=%s%s&forkpty-arg=%s" % (
            os.path.join(d, "fw.log"), args, fw)
        self.log = open(os.path.join(d, "cli.log"), "w")
        self.p = subprocess.Popen([cli, "--data-path", d, url], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                  stderr=self.log, text=True, bufsize=1)
        self.t0 = time.time()
        threading.Thread(target=self._read, daemon=True).start()
        self.dir = d

    def _read(self):
        for line in self.p.stdout:
            self.log.write("< " + line); self.log.flush()
            self.lines.put(line.rstrip("\r\n").lstrip("> ").strip())

    def cmd(self, c, timeout=10.0, done=("Done",)):
        """Send one CLI command, return its output lines up to Done / Error."""
        while not self.lines.empty(): self.lines.get_nowait()
        self.p.stdin.write(c + "\n"); self.p.stdin.flush()
        out, end = [], time.time() + timeout
        while time.time() < end:
            try: l = self.lines.get(timeout=0.2)
            except queue.Empty: continue
            if l == c or not l: continue
            if l in done or l.startswith("Error"):
                out.append(l); return out
            out.append(l)
        raise TimeoutError("%s: %r gave %r" % (self.name, c, out))

    def wait_state(self, want, timeout):
        end, s = time.time() + timeout, None
        while time.time() < end:
            s = self.cmd("state")[0]
            if s in want: return s, time.time()
            time.sleep(0.5)
        raise TimeoutError("%s: state %s, wanted %s" % (self.name, s, want))

    def close(self):
        try:
            self.p.stdin.write("exit\n"); self.p.stdin.flush(); self.p.wait(timeout=5)
        except Exception:
            self.p.kill()


def show(node, c, **kw):
    out = node.cmd(c, **kw)
    print("%s> %s" % (node.name, c))
    for l in out: print("    " + l)
    return out


def handshake(a):
    n = Node("n0", a.work, a.fw, a.cli, {"SOC_Z_PCAP_OUT": os.path.join(a.work, "n0-air.pcap")})
    try:
        for c in ("rcp version", "version", "state", "extaddr", "eui64", "channel", "panid"): show(n, c)
        # raw link: channel/panid/extaddr set on the RCP, a frame onto the air, then an energy scan
        show(n, "channel 13"); show(n, "panid 0xface")
        show(n, "scan energy 100", timeout=20)
        # an active scan transmits beacon requests on every channel (11-21 reach the air; 22-26 are CCA failures)
        show(n, "scan 13", timeout=20)
        time.sleep(0.5)
    finally:
        n.close()
    print(open(os.path.join(n.dir, "fw.log")).read().strip())
    print("air pcap: %d bytes" % os.path.getsize(os.path.join(a.work, "n0-air.pcap")))


def attach(a):
    base = 40000 + os.getpid() % 2000 * 2
    nodes = [Node("n%d" % i, a.work, a.fw, a.cli, {"SOC_Z_AIR": "%d:2:%d" % (base, i),
                                                    "SOC_Z_PCAP_OUT": os.path.join(a.work, "n%d-air.pcap" % i)})
             for i in range(2)]
    n0, n1 = nodes
    try:
        show(n0, "rcp version")
        for c in ("dataset init new", "dataset channel 13", "dataset panid 0x1234", "dataset extpanid 1111111122222222",
                  "dataset networkkey 00112233445566778899aabbccddeeff", "dataset networkname otrcp-sim",
                  "dataset commit active", "ifconfig up", "thread start"):
            show(n0, c)
        t0 = time.time()
        s, t = n0.wait_state(("leader",), 60)
        print("n0 state %s after %.1f s" % (s, t - t0))
        ds = n0.cmd("dataset active -x")[0]
        show(n1, "rcp version")
        for c in ("dataset set active " + ds, "ifconfig up", "thread start"): show(n1, c)
        t1 = time.time()
        s, t = n1.wait_state(("child", "router"), 90)
        print("n1 state %s after %.1f s" % (s, t - t1))
        s, t = n1.wait_state(("router",), 180)
        print("n1 state %s after %.1f s" % (s, t - t1))
        show(n0, "router table"); show(n1, "parent")
        ml = [l for l in n1.cmd("ipaddr mleid")][0]
        show(n0, "ping %s" % ml, timeout=20, done=("Done",))
        show(n0, "counters mac"); show(n1, "counters mac")
    finally:
        for n in nodes: n.close()
    for n in nodes:
        print("---- %s firmware log" % n.name); print(open(os.path.join(n.dir, "fw.log")).read().strip())


def faults(a):
    """One firmware, the model's fault knobs on: the first 3 TX-buffer claims refused, every 3rd source-60 result lost,
    the LO away from 4 s to 7 s after start. Active scans transmit a beacon request per channel; the firmware's
    counters show the claim retries, the lost-result path (push + GO again, then CCA failure + chain reset) and the
    transmits refused while away, and OpenThread's host keeps going (no hang, no reset)."""
    n = Node("n0", a.work, a.fw, a.cli, {"SOC_Z_CLAIM_REFUSE": "3", "SOC_Z_DROP_RESULT": "3", "SOC_Z_LOAWAY_MS": "4000,7000",
                                         "SOC_Z_PCAP_OUT": os.path.join(a.work, "n0-air.pcap")})
    try:
        show(n, "rcp version")
        show(n, "scan", timeout=30)
        time.sleep(max(0, 4.5 - (time.time() - n.t0)))
        show(n, "scan", timeout=30)              # inside the LO-away window
        time.sleep(max(0, 7.5 - (time.time() - n.t0)))
        show(n, "scan 13", timeout=30)
        show(n, "state")
    finally:
        n.close()
    print(open(os.path.join(n.dir, "fw.log")).read().strip())


def common_pan(path, limit=5000):
    """The most frequent destination PAN in the first frames of a LINKTYPE 195 capture (frames are not printed)."""
    c = collections.Counter()
    with open(path, "rb") as f:
        f.read(24)
        for _ in range(limit):
            h = f.read(16)
            if len(h) < 16: break
            n = struct.unpack("<IIII", h)[2]; fr = f.read(n)
            fc = fr[0] | fr[1] << 8
            if (fc >> 10) & 3 >= 2 and len(fr) > 5: c[fr[3] | fr[4] << 8] += 1
    return c.most_common(1)[0][0]


def replay(a):
    """The capture on channel 13 every 2 ms, from 0.1 s after start: the RCP forwards what is for its PAN to ot-cli,
    whose MAC counts the frames (it has no network key, so they stop at security). Only counters are printed."""
    n = Node("n0", a.work, a.fw, a.cli, {"SOC_Z_PCAP": a.pcap, "SOC_Z_PCAP_CH": "13", "SOC_Z_PCAP_GAP_MS": "2",
                                         "SOC_Z_PCAP_START_MS": "3000"})
    try:
        show(n, "rcp version")
        n.cmd("panid 0x%04x" % common_pan(a.pcap)); print("n0> panid <the capture's most common PAN>")
        show(n, "channel 13"); show(n, "ifconfig up")
        time.sleep(8)
        out = n.cmd("counters mac")
        print("n0> counters mac (receive side)")
        for l in out:
            if l.startswith("Rx") or l == "Done": print("    " + l)
    finally:
        n.close()
    print(open(os.path.join(n.dir, "fw.log")).read().strip())


def energy(node):
    """`scan energy` -> {channel: dBm}"""
    out = node.cmd("scan energy 50", timeout=20)
    return {int(m.group(1)): int(m.group(2)) for m in (re.match(r"\|\s*(\d+)\s*\|\s*(-?\d+)\s*\|", l) for l in out) if m}


def beacon_dbm(node):
    """`scan 13` -> the dBm of the first beacon heard, or None"""
    for l in node.cmd("scan 13", timeout=20):
        f = [x.strip() for x in l.strip("|").split("|")]
        if len(f) >= 5 and f[2] == "13": return int(f[3])
    return None


def calib_line(path):
    for l in open(path).read().splitlines():
        if l.startswith("otrcp: rx calibration"): return l
    return ""


def rxcal_block(flags=1, ref=40, gain_q8=-256, dmin=-37 * 256, dmax=127 * 256, zoff_q8=0, zch=(0,) * 11, floor=-66, sens=-68):
    """0xFFF4's 23-byte set form (rxcal.h)"""
    return struct.pack("<BBhhhh11bbb", flags, ref, gain_q8, dmin, dmax, zoff_q8, *zch, floor, sens)


def cal(a):
    fails = []
    def check(what, ok, info=""):
        print("%s %s %s" % ("PASS" if ok else "FAIL", what, info))
        if not ok: fails.append(what)

    # (1) the gateware register: node 1 runs at gain 40, then 46 from 20 s; node 0 forms a network and answers scans
    base = 42000 + os.getpid() % 2000 * 2
    T_MS = 20000
    n0 = Node("n0", a.work, a.fw, a.cli, {"SOC_Z_AIR": "%d:2:0" % base})
    n1 = Node("n1", a.work, a.fw, a.cli, {"SOC_Z_AIR": "%d:2:1" % base, "SOC_Z_RXGAIN": "40,%d,46" % T_MS})
    try:
        for c in ("dataset init new", "dataset channel 13", "dataset panid 0x1234", "dataset networkname otrcp-cal",
                  "dataset commit active", "ifconfig up", "thread start"):
            n0.cmd(c)
        n0.wait_state(("leader",), 60)
        e40, b40 = energy(n1), beacon_dbm(n1)
        print("n1 gain 40: energy %s, beacon %s dBm" % (e40, b40))
        time.sleep(max(0, T_MS / 1000 + 1 - (time.time() - n1.t0)))
        e46, b46 = energy(n1), beacon_dbm(n1)
        print("n1 gain 46: energy %s, beacon %s dBm" % (e46, b46))
    finally:
        for n in (n0, n1): n.close()
    check("gain register: energy scan 6 dB lower on every channel", len(e40) == 11 and all(e46[c] == e40[c] - 6 for c in e40),
          str({c: e46.get(c, 0) - e40[c] for c in e40}))
    check("gain register: a received beacon's RSSI 6 dB lower", b40 is not None and b46 == b40 - 6, "%s -> %s" % (b40, b46))
    line = calib_line(os.path.join(n1.dir, "fw.log"))
    # the sensitivity and the floor are referred to the input: the gain step moves the scale, not them (rxcal.c)
    check("gain register: the firmware ends at live gain 46, sensitivity still -68 dBm", "live gain 46 " in line and
          "sensitivity -68 dBm" in line, line)

    # (2) the host's push: vendor command 0xFFF4 over HCI (stdin), Spinel on a pty for ot-cli
    d = os.path.join(a.work, "hci"); os.makedirs(d, exist_ok=True)
    pty = os.path.join(d, "spinel.pty")
    env = dict(os.environ, SOC_SPINEL_PTY=pty)
    fw = subprocess.Popen([a.fw], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=open(os.path.join(d, "fw.log"), "w"),
                          env=env)
    def hci(op, params=b""):
        fw.stdin.write(bytes([1]) + struct.pack("<HB", op, len(params)) + params); fw.stdin.flush()
        buf = b""
        end = time.time() + 5
        while time.time() < end:
            buf += os.read(fw.stdout.fileno(), 4096)
            while len(buf) >= 3 and len(buf) >= 3 + buf[2]:
                ev, buf = buf[:3 + buf[2]], buf[3 + buf[2]:]
                if ev[1] == 0x0E and struct.unpack_from("<H", ev, 4)[0] == op: return ev[6], ev[7:]
        raise TimeoutError("no answer to %04x" % op)
    try:
        for _ in range(100):
            if os.path.exists(pty): break
            time.sleep(0.05)
        n = Node("n2", a.work, a.fw, a.cli, {}, url="spinel+hdlc+uart://%s" % pty)
        try:
            e0 = energy(n)
            st, r = hci(0xFFF4, rxcal_block(zoff_q8=3 * 256, sens=-71, floor=-69))
            check("0xFFF4 set accepted", st == 0 and r[1:24] == rxcal_block(zoff_q8=3 * 256, sens=-71, floor=-69),
                  "status %d, %s" % (st, r.hex()))
            e3 = energy(n)
            print("n2 energy before %s, after the push %s" % (e0, e3))
            check("0xFFF4 zoff +3 dB: energy scan 3 dB higher on every channel", len(e0) == 11 and
                  all(e3[c] == e0[c] + 3 for c in e0), str({c: e3.get(c, 0) - e0[c] for c in e0}))
            st, r = hci(0xFFF4)
            check("0xFFF4 read back: sensitivity -71, floor -69 (no gain register in this model run)", st == 0 and
                  struct.unpack("<b", r[28:29])[0] == -71 and struct.unpack("<b", r[29:30])[0] == -69 and r[25] == 0xFF, r.hex())
        finally:
            n.close()
    finally:
        fw.terminate(); fw.wait(5)
    check("the firmware ends with the pushed sensitivity", "sensitivity -71 dBm" in calib_line(os.path.join(d, "fw.log")),
          calib_line(os.path.join(d, "fw.log")))
    print("cal: %d failed" % len(fails) if fails else "cal: all passed")
    return 1 if fails else 0


def stamp(a):
    H = header(a.fw); CHAN, ZFOLD, BASE = H["SOF_LATENCY_CHAN"], H["SOF_LATENCY_ZFOLD"], 1 << 10      # BASE: a word without the bit
    fails = []
    def check(what, ok, info=""):
        print("%s %s %s" % ("PASS" if ok else "FAIL", what, info))
        if not ok: fails.append(what)
    for name, flags2, lat in (("chan", BASE, CHAN),
                              ("zfold", BASE | H["FLAGS2_ZFOLD"], ZFOLD)):
        # one node: its active scans' beacon requests come back through the capture (the model's self-reception),
        # so every frame it sends is also a frame it receives and stamps
        n = Node("n-" + name, a.work, a.fw, a.cli, {"SOC_Z_FLAGS2": "0x%x" % flags2})
        try:
            n.cmd("rcp version"); n.cmd("scan 13", timeout=20); n.cmd("scan 13", timeout=20)
            time.sleep(0.5)
        finally:
            n.close()
        log = open(os.path.join(n.dir, "fw.log")).read()
        fw = re.search(r"otrcp: rx stamps: SOF latency (\d+) samples \(([^)]*)\), last frame's end of SFD at timer (\d+) us, "
                       r"radio clock (\d+) us", log)
        md = re.search(r"model: SOF latency (\d+) samples, last captured frame's end of SFD at timer (\d+) us, radio clock (\d+) us", log)
        rx = re.search(r"otrcp: rx frames (\d+)", log)
        for l in log.splitlines():
            if l.startswith(("otrcp: rx", "model: SOF")): print("    [%s] %s" % (name, l))
        if not (fw and md and rx):
            check("%s: the firmware and the model report their stamps" % name, False); continue
        check("%s: X_OTR_FLAGS2 0x%05x -> the firmware takes the %d-sample SOF latency" % (name, flags2, lat),
              int(fw.group(1)) == lat == int(md.group(1)), "firmware %s (%s), model %s" % (fw.group(1), fw.group(2), md.group(1)))
        d = int(fw.group(3)) - int(md.group(2))
        check("%s: %s frames received; the last one's stamp is the model's end of SFD" % (name, rx.group(1)),
              int(rx.group(1)) > 0 and d == 0,
              "timer: firmware %s us, model %s us, diff %+d us (the other latency would be %+.1f us off); radio clock: "
              "firmware %s, model %s (%+d)" % (fw.group(3), md.group(2), d, (ZFOLD - CHAN) / 60,
                                              fw.group(4), md.group(3), int(fw.group(4)) - int(md.group(3))))
    print("stamp: %d failed" % len(fails) if fails else "stamp: all passed")
    return 1 if fails else 0


def interop(a):
    fails = []
    def check(what, ok, info=""):
        print("%s %s %s" % ("PASS" if ok else "FAIL", what, info)); ok or fails.append(what)
    n = Node("n0", a.work, a.fw, a.cli, {}, url=a.url)
    try:
        show(n, "rcp version")
        out = show(n, "diag start")
        check("diag start", out[-1] == "Done", out[-1])
        out = show(n, "diag rcpcaps srcmatchtable", timeout=60)
        size = {l.split()[0]: l.split()[-1] for l in out if "SrcMatchTableSize" in l}
        check("source-match table = the gateware's", size == {"ShortSrcMatchTableSize": str(SRC_MATCH),
                                                                        "ExtendedSrcMatchTableSize": str(SRC_MATCH)}, size)
        out = show(n, "diag rcpcaps spinel", timeout=60)
        mp = [l for l in out if "PHY_CHAN_MAX_POWER" in l]
        check("PHY_CHAN_MAX_POWER implemented", bool(mp) and mp[0].endswith("OK"), mp)
        caps = show(n, "diag rcpcaps capflags", timeout=30)
        check("rcpcaps capflags runs", caps[-1] == "Done", caps[-1])
        for c in ("diag channel 15", "diag power 0"):
            out = show(n, c)
            check(c, out[-1] == "Done", out[-1])
        out = show(n, "diag stats")
        check("diag stats", out[-1] == "Done", out[-1])
        out = show(n, "diag stop")
        check("diag stop", out[-1] == "Done", out[-1])
        for c in ("dataset init new", "dataset channel 15", "dataset commit active", "ifconfig up", "thread start"):
            out = show(n, c)
            check(c, out[-1] == "Done", out[-1])
        try:
            s, _ = n.wait_state(("leader",), 30)
            check("leader after diag", True, s)
        except TimeoutError as e:
            check("leader after diag", False, str(e))
    finally:
        n.close()
    if fails:
        print("FAILED: %s" % ", ".join(fails)); return 1
    print("all interop checks passed")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("what", choices=["handshake", "attach", "replay", "faults", "cal", "stamp", "interop"])
    ap.add_argument("pcap", nargs="?")
    ap.add_argument("--fw", default=NATIVE); ap.add_argument("--cli", required=True, help="OpenThread's ot-cli")
    ap.add_argument("--url", help="interop: another RCP's radio URL, instead of the firmware on a pty")
    a = ap.parse_args()
    if not os.path.exists(a.cli): ap.error(f"no ot-cli at {a.cli}")
    if not a.url and not os.path.exists(a.fw): ap.error(f"no firmware at {a.fw}: make otrcp-libs native-otrcp, or give --fw")
    if a.what == "replay" and not a.pcap: ap.error("replay needs a capture")
    a.fw = str(a.fw); a.work = tempfile.mkdtemp(prefix="otrcp-native-")
    print("work dir", a.work)
    sys.exit({"handshake": handshake, "attach": attach, "replay": replay, "faults": faults, "cal": cal, "stamp": stamp,
              "interop": interop}[a.what](a) or 0)
