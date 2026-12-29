# SPDX-License-Identifier: MIT
"""What the core talks to in the bench (bench.py): the radio's BLE timed transmitter and 802.15.4 transmitter as the
firmware sees them, a scripted-but-reacting BLE link-layer peer in either role (with link encryption), an 802.15.4
neighbour, an HCI host and a Spinel host. Protocol logic only as far as the firmware's paths need it.

Times: "stamp" = 60 MS/s samples since the bench's `now` was 0, unwrapped; one stamp = 2 clocks. "air" times are what
the firmware believes (ble_phy.c TXA / RXA), so a peer that answers T_IFS after a frame's air end lands in its window.
"""
import struct

from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from cryptography.hazmat.primitives.ciphers.aead import AESCCM

from ... import otrcp_regs as R
from .. import fwradio as F, hdlc
from ..fwradio import FIRMWARE_RADIO as P, HEADER, word

US = 60
TXLAT, SOFLAT, EXTRA, PORT = (HEADER["SOC_" + n] for n in ("TX_LATENCY", "RX_SOF_LATENCY", "RADIO_EXTRA", "IFS_PORT_LAT"))
TXA, RXA = TXLAT + EXTRA // 2, SOFLAT + (EXTRA - EXTRA // 2)
IFS = 150 * US
REPLY_D = IFS - PORT - EXTRA                    # EOF stamp -> the reply's BLE_AT stamp (ble_phy_tx)
AA_ADV = 0x8E89BED6
SENT, LATE, CANCELLED, ARMED, DONE = 0, 3, 5, 6, 7
PEER = bytes([0x01, 0x02, 0x03, 0x04, 0x05, 0xC6])   # static random, LE
OURS = bytes([0x55, 0x44, 0x33, 0x22, 0x11, 0xC0])
USED = list(range(27)); CHM = sum(1 << c for c in USED).to_bytes(5, "little")
LTK, RAND, EDIV = bytes(range(0x40, 0x50)), bytes(range(1, 9)), 0x1234


def rf_pos(ch): return {37: 0, 38: 12, 39: 39}.get(ch, ch + 1 if ch <= 10 else ch + 2)


class Radio:
    """BleTimedTx + BleTx towards the firmware (src_ble_result words) and BleRx (frames in). log: one dict per BLE_AT."""

    def __init__(self, b):
        self.b, self.buf, self.pos, self.att, self.armed, self.seq = b, bytearray(), 0, 0, None, 0
        self.peers, self.log, self.last_eof, self.tx_until = [], [], None, 0
        b.on_cmd.append(self.cmd)
        self.d = None
        self.bank257 = False                                            # X_SYS_STATUS [1]
        self.loss = 0.0; self.lrng = None; self.lost = [0, 0]           # frames lost on air: [ours, the peer's]

    def stamp(self): return self.b.cyc // 2 - self.d               # present stamp
    def clk(self, s): return 2 * (s + self.d)

    def sync(self):
        """after the first run: tie `now` to the clock count"""
        self.d = self.b.cyc // 2 - self.b.now

    def _res(self, t, st, seq, at):
        self.b.push(at, "ll", P.src_ble_result << 26 | 3 << 24 | t & 0xFFFFFF)
        self.b.push(at + 2, "ll", P.src_ble_result << 26 | 2 << 24 | st << 16 | seq << 8)

    def cmd(self, c, now, w):
        op = w >> 24
        if op == F.OP_BLE_PUSH3: self.buf += bytes([w & 255, w >> 8 & 255, w >> 16 & 255])
        elif op == F.OP_BLE_PUSH1: self.buf.append(w & 255)
        elif op == F.OP_BLE_SET: self.pos, self.att = (w & 63) - F.BLE_SLOT0, w >> 16 & 63
        elif op == F.OP_BLE_AT:
            est = c // 2 - self.d; cur = est + ((now - est + (1 << 23)) & 0xFFFFFF) - (1 << 23)     # `now`, unwrapped
            lead = ((w - now + (1 << 23)) & 0xFFFFFF) - (1 << 23)
            t = cur + lead; self.seq = self.seq + 1 & 255
            pdu = bytes(self.buf)
            if self.bank257: self.buf = bytearray()
            elif lead >= 2 and not self.armed:                             # an accepted arm takes the bank; the count is 8 bits, 0 = 256
                pdu = pdu[:(len(pdu) - 1) % 256 + 1]; self.buf = bytearray()   # (257 bytes: one goes out)
            e = dict(clock=c, lead=lead, len=len(pdu), t=t, kind="sched", since_eof=None, pos=self.pos, hdr=pdu[0] if pdu else None)
            if self.last_eof and abs(t - (self.last_eof[0] + REPLY_D)) < 30:
                e.update(kind="ifs", since_eof=c - self.last_eof[1])
            if lead < 1 << 22: self.log.append(e)                        # not the driver's 70 ms arm-and-cancel (tx_discard)
            if self.armed:
                self._res(t, ARMED, self.seq, self.b.cyc + 4); return
            if lead < 2:
                e["late"] = True
                self._res(t, LATE, self.seq, self.b.cyc + 4)
                return
            self.armed = (t, self.pos, pdu, self.seq)
            self.b.at(self.clk(t), lambda _c, a=self.armed: self._start(a))
        elif op == F.OP_BLE_CTL and w & 1:
            if self.armed:                                               # the fill bank keeps its bytes
                a, self.armed = self.armed, None
                self._res(a[0], CANCELLED, a[3], self.b.cyc + 4)

    def _start(self, a):
        if self.armed is not a:
            return
        self.armed = None
        t, pos, pdu, seq = a
        air = (1 + 4 + len(pdu) + 3) * 8 * US
        self._res(t, SENT, seq, self.b.cyc + 2)
        self._res(t, DONE, seq, self.clk(t + air))
        self.tx_until = t + TXA + air
        for p in self.peers:
            L = getattr(p, "link", None)
            if L is not None:
                L.on_air(pdu)
                if self.loss and self.lrng.random() < self.loss: self.lost[0] += 1; continue
            p.heard(pos, pdu, t + TXA, t + TXA + air)

    def to_fw(self, pos, pdu, air_start, crc=1):
        """a frame for the firmware's receiver; returns its air end"""
        if self.loss and any(getattr(p, "link", None) for p in self.peers) and self.lrng.random() < self.loss: crc = 0; self.lost[1] += 1
        s = air_start + RXA
        c = self.clk(s)
        assert c > self.b.cyc, (c, self.b.cyc)
        self.b.push(c, "bsof", pos, 0x0050)
        for k, x in enumerate(pdu):
            self.b.push(c + 960 * (k + 1), "bbyte", pos, x)
        eof = s + 480 * (len(pdu) + 3)
        self.b.push(self.clk(eof), "beof", pos, crc)
        self.b.at(self.clk(eof), lambda cc: setattr(self, "last_eof", (eof, cc)))
        return air_start + (1 + 4 + len(pdu) + 3) * 8 * US


class Link:
    """One side of a connection: acknowledgement, a queue of PDUs, the control procedures a peer must answer, and link
    encryption (Core Vol 6 Part B 5.1.3, Part E)."""

    def __init__(self, central, rng):
        self.central, self.rng = central, rng
        self.sn = self.nesn = 0; self.q = []; self.cur = None
        self.enc_tx = self.enc_rx = False; self.ctr_tx = self.ctr_rx = 0
        self.rx_data, self.rx_ctrl, self.mic_bad, self.dup, self.resent = [], [], 0, 0, 0
        self.encrypted_at = None; self.limit = 251
        self.seen, self.reused, self.keys = {}, [], 0                    # on_air

    def _nonce(self, ctr, from_central):
        n = bytearray(ctr.to_bytes(5, "little")); n[4] |= 0x80 if from_central else 0
        return bytes(n) + self.iv

    def on_air(self, pdu):
        """every encrypted frame of our side's, heard by the peer or not: one packet counter value goes with one ciphertext
        (a second one under the same key, IV and counter would give away the keystream)"""
        if not self.enc_rx or len(pdu) < 3: return
        new = (pdu[0] >> 3 & 1) == self.nesn
        k = (self.keys, self.ctr_rx - (not new)); v = (pdu[0] & 0xE3, pdu[2:])
        if self.seen.setdefault(k, v) != v: self.reused.append((k, len(pdu)))

    def key(self, ltk):
        self.keys += 1
        e = Cipher(algorithms.AES(ltk[::-1]), modes.ECB()).encryptor()
        self.aead = AESCCM(e.update((self.skdm + self.skds)[::-1]), tag_length=4); self.iv = self.ivm + self.ivs

    def next(self):
        if self.cur is None:
            llid, pl = self.q.pop(0) if self.q else (1, b"")
            if llid != 3 and len(pl) > self.limit:                       # what the other side said it takes (LENGTH_REQ)
                self.q.insert(0, (1, pl[self.limit:])); pl = pl[:self.limit]
            self.cur = [llid, pl, False]
        elif self.cur[2]:
            self.resent += 1
        self.cur[2] = True
        llid, pl, _ = self.cur
        h = llid | self.nesn << 2 | self.sn << 3 | (1 << 4 if self.q else 0)
        if self.enc_tx and pl:
            pl = self.aead.encrypt(self._nonce(self.ctr_tx, self.central), pl, bytes([h & 0xE3]))
        return bytes([h, len(pl)]) + pl

    def receive(self, pdu):
        h, pl = pdu[0], pdu[2:]
        if (h >> 2 & 1) != self.sn and self.cur and self.cur[2]:       # ours is acknowledged
            if self.enc_tx and self.cur[1]: self.ctr_tx += 1
            self.sn ^= 1; done = self.cur; self.cur = None
            if done[0] == 3: self._sent_ctrl(done[1])
        if (h >> 3 & 1) != self.nesn:
            self.dup += 1; return
        self.nesn ^= 1
        if not pl: return
        if self.enc_rx:
            try: pl = self.aead.decrypt(self._nonce(self.ctr_rx, not self.central), pl, bytes([h & 0xE3]))
            except Exception: self.mic_bad += 1; return
            self.ctr_rx += 1
        if h & 3 == 3: self._ctrl(pl)
        else: self.rx_data.append(pl)

    def start_encryption(self):                                         # as central
        self.skdm, self.ivm = self.rng.randbytes(8), self.rng.randbytes(4)
        self.q.append((3, bytes([3]) + RAND + struct.pack("<H", EDIV) + self.skdm + self.ivm))

    def _sent_ctrl(self, pl):
        pass

    def _ctrl(self, pl):
        op = pl[0]; self.rx_ctrl.append(op); out = self.q
        if op == 0x08: out.append((3, bytes([0x09, 0x21, 0, 0, 0, 0, 0, 0, 0])))        # FEATURE_REQ -> RSP: encryption, DLE
        elif op == 0x0E: out.append((3, bytes([0x09, 0x21, 0, 0, 0, 0, 0, 0, 0])))      # PERIPHERAL_FEATURE_REQ
        elif op == 0x0C: out.append((3, bytes([0x0C, 9, 0x5D, 0, 1, 0])))               # VERSION_IND
        elif op == 0x14:
            self.limit = min(251, struct.unpack_from("<H", pl, 1)[0])
            out.append((3, bytes([0x15]) + struct.pack("<4H", 251, 2120, 251, 2120)))   # LENGTH_REQ
        elif op == 0x12: out.append((3, b"\x13"))                                        # PING
        elif op == 0x03:                                                                 # ENC_REQ (we are the peripheral)
            self.skdm, self.ivm = pl[11:19], pl[19:23]
            self.skds, self.ivs = self.rng.randbytes(8), self.rng.randbytes(4)
            out.insert(0, (3, bytes([4]) + self.skds + self.ivs)); out.insert(1, (3, b"\x05"))
            self.key(LTK); self._arm_rx = True
        elif op == 0x04: self.skds, self.ivs = pl[1:9], pl[9:13]; self.key(LTK)            # ENC_RSP
        elif op == 0x05:                                                                 # START_ENC_REQ
            self.enc_tx = self.enc_rx = True; self.ctr_tx = self.ctr_rx = 0
            out.insert(0, (3, b"\x06"))
        elif op == 0x06:                                                                 # START_ENC_RSP
            if not self.central: self.enc_tx = True; self.ctr_tx = 0; out.insert(0, (3, b"\x06"))
            self.encrypted_at = True
        elif op in (0x02, 0x07, 0x0D, 0x11, 0x15, 0x09, 0x13): pass
        else: out.append((3, bytes([0x07, op])))

    def before_reply(self):
        """as peripheral: the central encrypts from its answer to START_ENC_REQ on"""
        if not self.central and getattr(self, "_arm_rx", False) and self.cur and self.cur[0] == 3 and self.cur[1][:1] == b"\x05":
            self.enc_rx = True; self.ctr_rx = 0; self._arm_rx = False


class Csa1:
    def __init__(self, hop, chm):
        self.hop, self.used = hop, [c for c in range(37) if chm[c // 8] >> (c % 8) & 1]; self.un = 0

    def next(self):
        self.un = (self.un + self.hop) % 37
        return self.un if self.un in self.used else self.used[self.un % len(self.used)]


class Peripheral:
    """A connectable advertiser that our side connects to (we are the central)."""

    def __init__(self, radio, rng, adv_itvl_us=20000, notify=None):
        self.r, self.rng, self.link = radio, rng, None
        radio.peers.append(self)
        self.itvl, self.adv_end, self.connect_err, self.anchors, self.events, self.notify = adv_itvl_us, None, None, [], [], notify

    def start(self, clock): self.r.b.at(clock, self.adv)

    def adv(self, c):
        if self.link: return
        t = self.r.stamp() + 200
        for k, pos in enumerate((0, 12)):
            e = self.r.to_fw(pos, bytes([0x40, 6 + 3]) + PEER + b"\x02\x01\x06", t + k * 1000 * US)
            self.r.b.at(self.r.clk(e - 10), lambda _c, x=(e, pos): setattr(self, "adv_end", x))
        self.r.b.at(c + (self.itvl + self.rng.randrange(10000)) * 120, self.adv)

    def heard(self, pos, pdu, start, end):
        if self.link is None:
            if pdu[0] & 15 == 3 and pdu[8:14] == PEER:                   # SCAN_REQ
                self.r.to_fw(pos, bytes([0x44, 6]) + PEER, end + IFS)
            if pdu[0] & 15 == 5 and pdu[8:14] == PEER:
                self.connect_err = start - (self.adv_end[0] + IFS)
                ll = pdu[14:]
                self.aa, self.wsize, self.woff, self.interval = ll[0:4], ll[7], *struct.unpack_from("<2H", ll, 8)
                self.csa = Csa1(ll[21] & 31, ll[16:21]); self.ch = None
                self.link = Link(False, self.rng); self.win0 = end + 1250 * US * (1 + self.woff)
                self.n = -1; self.last = None
            return
        ival = self.interval * 1250 * US
        n = 0 if self.last is None else self.n + round((start - self.anchor) / ival)
        first = self.last is None or n != self.n
        if first:
            if self.last is None:
                self.anchor0 = start; self.first_off = start - self.win0
            while self.n < n: self.n += 1; self.ch = self.csa.next()
            self.anchor = start
            self.anchors.append(start - (self.anchor0 + n * ival))
            self.events.append(dict(n=n, frames=0))
            if self.notify: self.notify(self.link, n)
        self.last = start
        ok = rf_pos(self.ch) == pos
        self.events[-1]["frames"] += 1; self.events[-1]["ok"] = ok
        if not ok: return
        self.link.receive(pdu)
        rep = self.link.next(); self.link.before_reply()
        self.r.to_fw(pos, rep, end + IFS)


class Central:
    """A central that connects to our advertising and runs connection events (we are the peripheral)."""

    def __init__(self, radio, rng, interval=6, encrypt_at=None, write=None):
        self.r, self.rng, self.link, self.interval = radio, rng, None, interval
        radio.peers.append(self)
        self.encrypt_at, self.write, self.events, self.reply_err = encrypt_at, write, [], []

    def heard(self, pos, pdu, start, end):
        if self.link is None:
            if pdu[0] & 15 == 0 and pdu[2:8] == OURS:
                aa, hop = 0x71764129, 7
                ll = struct.pack("<I", aa) + b"\x33\x5f\x2a" + bytes([1]) + struct.pack("<4H", 0, self.interval, 0, 100) + CHM + bytes([7 << 5 | hop])
                e = self.r.to_fw(pos, bytes([0xC5, 34]) + PEER + OURS + ll, end + IFS)
                self.link, self.csa, self.n = Link(True, self.rng), Csa1(hop, CHM), 0
                self.anchor0 = e + (1250 + 100) * US
                self.r.b.at(self.r.clk(self.anchor0 - 200 * US), self.event)
            return
        self.reply_err.append(start - (self.end + IFS)); self.got = True
        self.link.receive(pdu)
        if (pdu[0] >> 4 & 1 or self.link.q or self.link.cur) and end + IFS + 6000 * US < self.anchor + self.interval * 1250 * US and self.events[-1]["frames"] < 6:
            self.send(end + IFS)

    def send(self, t):
        self.events[-1]["frames"] += 1
        self.end = self.r.to_fw(self.pos, self.link.next(), t)

    def event(self, c):
        if self.events: self.events[-1]["ok"] = self.got
        self.anchor = self.anchor0 + self.n * self.interval * 1250 * US
        self.pos, self.got = rf_pos(self.csa.next()), False
        if self.encrypt_at == self.n: self.link.start_encryption()
        elif self.write: self.write(self.link, self.n)
        self.events.append(dict(n=self.n, frames=0, ok=None)); self.n += 1
        self.send(self.anchor)
        self.r.b.at(self.r.clk(self.anchor + self.interval * 1250 * US - 200 * US), self.event)


class Hci:
    """The host on the HCI mailbox: H4 packets in, events out (parsed), credits for ACL data."""

    def __init__(self, b):
        self.b, self.cur, self.pkts, self.wait, self.on_event, self.credits, self.handle = b, bytearray(), [], {}, [], 8, None
        self.status = []
        self.t_next, self.acl_sent, self.cq = 0, 0, []
        b.on_word.append(self.word)

    def word(self, c, now, w):
        if w >> 26 != P.src_mailbox: return
        k = w >> 24 & 3
        if k == 1:
            if not self.cur: self.t0 = c
            self.cur.append(w & 255)
        elif k == 2:
            p, self.cur = bytes(self.cur), bytearray()
            self.pkts.append((self.t0, c, p))
            if p[:2] == b"\x04\x0e" and len(p) >= 6:
                self._done(p[4] | p[5] << 8, p[6:])
            elif p[:2] == b"\x04\x0f":
                self._done(p[5] | p[6] << 8, p[3:4])
            elif p[:2] == b"\x04\x13": self.credits += p[6] | p[7] << 8
            for f in self.on_event: f(c, p)

    def _done(self, op, ret):
        if op not in self.wait: return
        f = self.wait.pop(op)
        self.status.append((op, ret[0]))
        if f: f(ret)
        if self.cq: self._issue(*self.cq.pop(0))

    def _issue(self, op, params, cb):
        self.wait[op] = cb
        self.send(bytes([1, op & 255, op >> 8, len(params)]) + params)

    def send(self, p, at=None):
        t = max(self.t_next, self.b.cyc + 4, int(at or 0))
        self.t_next = self.b.host([word(P.op_mailbox, x) | (k == len(p) - 1) << 8 for k, x in enumerate(p)], at=t, gap=8) + 200

    def cmd(self, op, params=b"", cb=None):
        """one command at a time (the controller has one command buffer)"""
        if self.wait: self.cq.append((op, params, cb))
        else: self._issue(op, params, cb)

    def acl(self, n, tag=0):
        """an ATT Write Command of n value bytes, if a buffer is free"""
        if self.credits < 1 or self.handle is None: return False
        att = bytes([0x52, 0x03, 0x00]) + bytes([tag & 255]) * n
        l2 = struct.pack("<HH", len(att), 4) + att
        self.credits -= 1; self.acl_sent += 1
        self.send(b"\x02" + struct.pack("<HH", self.handle, len(l2)) + l2)
        return True


PAN, SHORT, NBR, SLOT = 0x1234, 0x2001, 0x2002, 2             # channel 13


class Thread:
    """The 802.15.4 side: the radio's MAC towards the firmware (GO -> CSMA -> frame -> ACK -> result word), a neighbour's
    frames in, and the Spinel host. fwd: (length, frame end clock, first Spinel byte's clock, last byte's); txl: (length,
    last request byte -> GO, clocks); ts_err: STREAM_RAW timestamp minus the true end of SFD, us."""

    def __init__(self, b, radio, rng):
        self.b, self.r, self.rng, self.buf = b, radio, rng, bytearray()
        self.frame = hdlc.Unframe()
        self.out, self.tid, self.done = [], 0, {}
        self.rx_pending, self.fwd, self.ts_err, self.txl, self.tx_req, self.gos, self.air_until = {}, [], [], [], {}, [], 0
        self.sent_rx, self.t_next = 0, 0
        b.on_cmd.append(self.cmd); b.on_word.append(self.word)

    # ---- host side
    def spinel(self, cmd, prop, payload=b"", at=None):
        self.tid = self.tid % 14 + 1
        p = bytes([0x80 | self.tid, cmd, *([prop] if prop < 128 else [0x80 | prop & 127, prop >> 7])]) + payload
        t = max(self.t_next, self.b.cyc + 4, int(at or 0))
        last = self.b.host(R.rx2_words(P, hdlc.frame(p)), at=t, gap=8); self.t_next = last + 400
        return self.tid, last

    def bring_up(self, at):
        keys = b"".join(struct.pack("<H", 16) + bytes([k]) * 16 for k in (1, 2, 3))
        seq = [(3, 0x20, b"\x01"), (3, 0x36, struct.pack("<H", PAN)), (3, 0x35, struct.pack("<H", SHORT)), (3, 0x34, bytes(range(1, 9))),
               (3, 0x21, bytes([13])), (3, 0x800, bytes([8, 1]) + keys), (3, 0x801, struct.pack("<I", 100)), (3, 0x37, b"\x01")]
        for k, s in enumerate(seq): self.b.at(at + 60000 * k, lambda _c, s=s: self.spinel(*s))
        return at + 60000 * len(seq)

    def transmit(self, n, secured=True):
        """STREAM_RAW: a unicast data frame of n octets (FCS included), secured by the RCP (level 5, key id mode 1)"""
        seq = self.rng.randrange(256)
        mhr = struct.pack("<HBHHH", 0x9869 if secured else 0x9861, seq, PAN, NBR, SHORT) + (bytes([0x0D, 0, 0, 0, 0, 1]) if secured else b"")
        psdu = mhr + bytes(n - 2 - len(mhr)) + bytes(2)
        tid, last = self.spinel(3, 0x71, struct.pack("<H", n) + psdu + bytes([13, 4, 3, 1, 0, 0, 0]) + bytes(8) + bytes([13, 0x7F]))
        self.tx_req[tid] = (n, last); self.last_req = (n, last)
        return tid

    def word(self, c, now, w):
        if w >> 26 != P.src_rcp_mailbox or w >> 24 & 3 != 1: return
        f = self.frame.byte(w & 255, c)
        if f: self.host_frame(self.frame.first, c, f)

    def host_frame(self, t0, t1, f):
        self.out.append((t0, t1, f))
        if len(f) > 3 and f[1] == 6 and f[2] == 0x71:
            n = struct.unpack_from("<H", f, 3)[0]; p = f[5:5 + n]
            ts = struct.unpack_from("<Q", f, 5 + n + 8)[0]
            k = self.rx_pending.pop(p[2], None)
            if k:
                self.fwd.append((n, k[1], t0, t1)); self.ts_err.append(ts - k[0])
        elif len(f) > 3 and f[0] & 15 and f[1] == 6 and f[2] == 0 and f[0] & 15 in self.tx_req:
            self.done[f[0] & 15] = f[3]; self.tx_done = (t1, f[3])

    # ---- the air
    def cmd(self, c, now, w):
        op = w >> 24
        if op == F.OP_PUSH3: self.buf += bytes([w & 255, w >> 8 & 255, w >> 16 & 255])
        elif op == F.OP_PUSH: self.buf.append(w & 255)
        elif op == F.OP_GO:
            f, self.buf = bytes(self.buf), bytearray()
            n, last = self.last_req
            self.txl.append((n, c - last)); self.gos.append(c)
            self.b.push(self.b.cyc + 2, "state", 0b10)                    # not idle, active
            t = max(self.b.cyc, self.air_until) + (self.rng.randrange(8) * 320 + 320) * 120
            air = (6 + len(f) + 1) * 32 * 120                              # SHR + PHR in f[0], + FCS
            self.air_until = t + air + 1000 * 120
            self.b.push(t, "state", 0b1010); self.b.push(t + air, "state", 0b10)
            seq, ar = f[3], f[1] >> 5 & 1
            if ar:
                a = bytes([0x02, 0x00, seq]); self._frame(t + air + (192 + 160) * 120, a + hdlc.psdu_fcs(a), ar=0, track=False)
            end = t + air + ((192 + 352 + 20) * 120 if ar else 20)
            self.b.push(end, "mac", F.SRC_MAC << 26 | 2 << 24 | (0 if ar else 3) << 16 | seq << 8)
            self.b.push(end + 2, "state", 1)

    def _frame(self, t_sfd, psdu, ar, track=True, rssi=60):
        """psdu into the firmware's slot, its SFD ending at clock t_sfd"""
        s = t_sfd + 2 * F.SOF_LATENCY_CHAN
        self.b.push(s, "zsof", SLOT, rssi)
        for k, x in enumerate(psdu): self.b.push(s + 3840 * (k + 2), "zbyte", SLOT, x)
        e = s + 3840 * (len(psdu) + 1) + 4
        self.b.push(e, "zeof", SLOT, 1 | ar << 1)
        if ar: self.b.push(e + 6, "zack", SLOT, 0)
        if track: self.rx_pending[psdu[2]] = (t_sfd / 120, e)
        return e

    def neighbour(self, n, ar=1):
        """a frame from the neighbour to us, now (skipped while the channel is ours)"""
        if self.b.cyc < self.air_until: return False
        self.sent_rx += 1; seq = self.sent_rx & 255
        mhr = struct.pack("<HBHHH", 0x9849 | ar << 5, seq, PAN, SHORT, NBR) + bytes([0x0D, 0, 1, 0, 0, 1])
        p = mhr + bytes([seq]) * (n - 2 - len(mhr))
        e = self._frame(self.b.cyc + 200, p + hdlc.psdu_fcs(p), ar)
        self.air_until = e + 600 * 120
        return True
