# SPDX-License-Identifier: MIT
"""The two checksums on one polynomial, and Spinel's framing of bytes (HDLC-lite: flags, escapes, checksum)."""
import struct


def _crc(data, c):
    for b in data:
        c ^= b
        for _ in range(8): c = c >> 1 ^ 0x8408 if c & 1 else c >> 1
    return c


def psdu_fcs(data): return struct.pack("<H", _crc(data, 0))                     # of an 802.15.4 frame
def _fcs(data): return struct.pack("<H", _crc(data, 0xFFFF) ^ 0xFFFF)


def frame(p):
    return b"\x7e" + b"".join(bytes([0x7D, b ^ 0x20]) if b in (0x7E, 0x7D, 0x11, 0x13, 0xF8) else bytes([b]) for b in p + _fcs(p)) + b"\x7e"


class Unframe:
    """Bytes in, one at a time; byte() returns a frame's contents when it ends, else None. `first` is what the caller said of its first byte."""

    def __init__(self): self.cur, self.esc, self.first = bytearray(), False, None

    def byte(self, x, mark=None):
        if x == 0x7E:
            f, self.cur, self.esc = bytes(self.cur), bytearray(), False
            if len(f) < 3: return None
            assert _fcs(f[:-2]) == f[-2:], f"checksum of {f.hex()}"
            return f[:-2]
        if x == 0x7D: self.esc = True; return None
        if not self.cur: self.first = mark
        self.cur.append(x ^ 0x20 if self.esc else x); self.esc = False


def unframe(stream):
    u = Unframe(); return [f for f in map(u.byte, stream) if f is not None]
