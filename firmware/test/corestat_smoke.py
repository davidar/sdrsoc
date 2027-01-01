#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Vendor command 0xFFF6 (make native CORESTAT=1) on the native controller: the three pages, clear, refusals.
usage: corestat_smoke.py <sdrsoc-ll>"""
import os, select, struct, subprocess, sys

p = subprocess.Popen([sys.argv[1]], stdin=subprocess.PIPE, stdout=subprocess.PIPE, bufsize=0)
buf = b""


def read(n, t=5.0):
    global buf
    while len(buf) < n:
        assert select.select([p.stdout], [], [], t)[0], "timeout"
        buf += os.read(p.stdout.fileno(), 4096)
    r, buf = buf[:n], buf[n:]
    return r


def cmd(op, params=b""):
    p.stdin.write(struct.pack("<BHB", 1, op, len(params)) + params)
    while True:
        h = read(3); body = read(h[2])
        if h[1] == 0x0E and struct.unpack_from("<H", body, 1)[0] == op: return body[3], body[4:]
        if h[1] == 0x0F and struct.unpack_from("<H", body, 2)[0] == op: return body[0], b""


def check(what, ok):
    print("PASS" if ok else "FAIL", what)
    if not ok: p.kill(); sys.exit(1)


check("reset", cmd(0x0C03)[0] == 0)
for page, n in ((0, 26), (1, 19), (2, 22), (3, 16)):
    st, r = cmd(0xFFF6, bytes([page]))
    check("page %d: %d words" % (page, n), st == 0 and len(r) == 4 + 4 * n and r[0] == 1 and r[1] == page)
c = struct.unpack("<26I", cmd(0xFFF6, b"\0\1")[1][4:])
check("one start, no panic, events counted", c[20:22] == (1, 0) and c[14] >= 1)
check("clear restarts the maxima, not the counts", struct.unpack("<26I", cmd(0xFFF6, b"\0")[1][4:])[20] == 1)
check("unknown page refused", cmd(0xFFF6, b"\4")[0] == 0x12)
check("no page refused", cmd(0xFFF6)[0] == 0x12)
p.kill(); print("all passed")
