#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Random programs for late_irq.cpp: an interrupt handler that notes mstatus, mie, mcause and mepc on entry, and a critical section behind each way
of turning interrupts off, with random neighbours.    late_irq.py N SEED EXTERNAL(0|1) > programs.txt"""
import random, sys
N, seed, ext = int(sys.argv[1]), int(sys.argv[2]), int(sys.argv[3]); R = random.Random(seed)
I = lambda op, f3, rd, r1, im: (im & 0xfff) << 20 | r1 << 15 | f3 << 12 | rd << 7 | op
S = lambda f3, r1, r2, im: (im >> 5 & 127) << 25 | r2 << 20 | r1 << 15 | f3 << 12 | (im & 31) << 7 | 0x23
RR = lambda f7, f3, rd, r1, r2: f7 << 25 | r2 << 20 | r1 << 15 | f3 << 12 | rd << 7 | 0x33
csr = lambda f3, rd, k, r1: k << 20 | r1 << 15 | f3 << 12 | rd << 7 | 0x73
lui = lambda rd, v: v & 0xfffff000 | rd << 7 | 0x37
MST, MIE, NOP = 0x300, 0x304, 0x13
IO, DATA = 27, 26                                   # x27 = the test bench's registers, x26 = RAM for the neighbours; the handler has x28 to x31


def neighbour(room):
    a, b, d = R.randrange(5, 16), R.randrange(5, 16), R.randrange(5, 16); k = R.random()
    if k < .3: return [I(0x13, R.choice([0, 4, 6, 7]), d, a, R.randrange(64))]
    if k < .4: return [NOP]
    if k < .5: return [RR(1, R.randrange(4), d, a, b)]
    if k < .57: return [RR(1, R.randrange(4, 8), d, a, b)]
    if k < .7: return [I(3, 2, d, DATA, 4 * R.randrange(64))]
    if k < .8: return [S(2, DATA, a, 4 * R.randrange(64))]
    if k < .85: return [I(3, 2, d, IO, 0)]                                                    # an uncached load
    if k < .92: return [(0 << 25 | b << 20 | a << 15 | R.randrange(2) << 12 | 4 << 8 | 0x63), NOP]    # a branch over one, taken or not
    if k < .96: return [0x00010001]                                                          # two c.nop
    return [csr(2, d, R.choice([MST, MIE]), 0)]


def off():
    """(instructions, index of the one that turns interrupts off): x4 = MIE's bit, x3 = all of mie, x0"""
    return R.choice([csr(3, 5, MST, 4), csr(7, 5, MST, 8), csr(3, 0, MST, 4), csr(1, 5, MST, 0), csr(5, 0, MST, 0), csr(1, 5, MIE, 0), csr(3, 5, MIE, 3)])


for n in range(N):
    H = [csr(2, 28, MST, 0), csr(2, 29, MIE, 0), csr(2, 30, 0x342, 0), csr(2, 31, 0x341, 0),
         S(2, IO, 28, 4), S(2, IO, 29, 8), S(2, IO, 30, 12), S(2, IO, 31, 16), S(2, IO, 0, 20), I(3, 2, 28, IO, 0), NOP, NOP, NOP, NOP, 0x30200073]
    P = [lui(IO, 0xf0000000), lui(DATA, 0x2000), I(0x13, 0, 4, 0, 8), lui(3, 0x1000), I(0x13, 0, 3, 3, -0x778), I(0x13, 0, 1, 0, 0x100), csr(1, 0, 0x305, 1)]
    if ext: P += [I(0x13, 0, 1, 0, -1), csr(1, 0, 0xbc0, 1)]                             # the interrupt array's own mask
    P += [I(0x13, 0, 20, 0, 2), csr(2, 0, MIE, 3), csr(2, 0, MST, 4)]
    loop = len(P); clears = []
    for _ in range(3):
        for _ in range(R.randrange(5)): P += neighbour(0)
        o = off(); clears.append(len(P)); P.append(o)
        for _ in range(R.randrange(1, 7)): P += neighbour(0)
        P += [csr(2, 0, MIE, 3), csr(2, 0, MST, 4)]
    for _ in range(3): P += neighbour(0)
    P += [I(0x13, 0, 20, 20, -1)]; back = 4 * (loop - len(P))
    P += [(back >> 12 & 1) << 31 | (back >> 5 & 63) << 25 | 0 << 20 | 20 << 15 | 1 << 12 | (back >> 1 & 15) << 8 | (back >> 11 & 1) << 7 | 0x63, S(2, IO, 0, 24), 0x6f]
    wait = R.choice([(100, 100), (100, 100), (50, 50), (100, 30), (30, 100)]); line = R.randrange(3 if ext else 2)
    print(n, line, *wait, len(H), len(P), *(f"{0x1000 + 4 * c:x}" for c in clears), *(f"{w:x}" for w in H + P))
