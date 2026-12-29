# SPDX-License-Identifier: MIT
"""Aes128 (aes.py with the vendored core) in Icarus Verilog against the FIPS-197 vectors and amaranth_crypto's reference, and what the
firmware relies on: the byte order, and how long it takes. Needs iverilog and vvp."""
import random, subprocess

import pytest
from amaranth.back import verilog
from amaranth_crypto.aes import aes128_encrypt

from sdrsoc.aes import (Aes128, verilog_files, KEY0, BLOCK0, CTRL, STATUS, ID, RESULT0, CTRL_INIT, CTRL_NEXT, ST_READY, ST_VALID, AES_ID)
from sdrsoc.sim.tools import find_tool, missing_tools


def words(b): return [int.from_bytes(b[i:i + 4], "little") for i in range(0, 16, 4)]
def unwords(w): return b"".join(x.to_bytes(4, "little") for x in w)


FIPS_C1 = (bytes(range(16)), bytes.fromhex("00112233445566778899aabbccddeeff"),
           bytes.fromhex("69c4e0d86a7b0430d8cdb78070b4c55a"))
FIPS_B = (bytes.fromhex("2b7e151628aed2a6abf7158809cf4f3c"), bytes.fromhex("3243f6a8885a308d313198a2e0370734"),
          bytes.fromhex("3925841d02dc09fbdc118597196a0b32"))

TB = r"""
`timescale 1ns/1ps
module tb;
  reg clk = 0, rst = 1; always #5 clk = ~clk;
  reg [3:0] addr = 0; reg [31:0] wdata = 0; reg we = 0;
  wire [31:0] rdata; wire ready, valid;
  aes128 dut(.clk(clk), .rst(rst), .addr(addr), .wdata(wdata), .we(we), .rdata(rdata), .ready(ready), .valid(valid));
  integer fd, n, op, a, d, cyc;
  initial begin
    fd = $fopen("ops.txt", "r");
    repeat (3) @(posedge clk); #1 rst = 0; @(posedge clk); #1;
    while (!$feof(fd)) begin
      n = $fscanf(fd, "%h %h %h\n", op, a, d);
      if (n == 3) begin
        if (op == 1) begin                // write: taken at the next rising edge
          addr = a; wdata = d; we = 1; @(posedge clk); #1 we = 0;
        end else if (op == 2) begin       // poll STATUS until (status & d) == d; report clocks since the last write
          addr = a; cyc = 0;
          while ((rdata & d) != d && cyc < 10000) begin @(posedge clk); #1 cyc = cyc + 1; end
          $display("W %0d", cyc);
        end else if (op == 3) begin       // read
          addr = a; #1 $display("R %08x", rdata);
        end else if (op == 4) begin       // idle clocks
          repeat (d) @(posedge clk); #1;
        end
      end
    end
    $finish;
  end
endmodule
"""


class Bench:
    def __init__(self):
        self.ops = []

    def wr(self, a, d): self.ops.append(f"1 {a:x} {d & 0xFFFFFFFF:x}")
    def wait(self, mask): self.ops.append(f"2 {STATUS:x} {mask:x}")
    def rd(self, a): self.ops.append(f"3 {a:x} 0")
    def idle(self, n): self.ops.append(f"4 0 {n:x}")

    def key(self, k):
        for i, w in enumerate(words(k)): self.wr(KEY0 + i, w)

    def block(self, b):
        for i, w in enumerate(words(b)): self.wr(BLOCK0 + i, w)

    def result(self):
        for i in range(4): self.rd(RESULT0 + i)


@pytest.fixture(scope="module")
def sim(tmp_path_factory):
    if why := missing_tools("iverilog", "vvp"): pytest.skip(why)
    d = tmp_path_factory.mktemp("aes")
    top = Aes128()
    (d / "aes128.v").write_text(verilog.convert(top, name="aes128", ports=top.ports()))
    (d / "tb.v").write_text(TB)
    subprocess.run([find_tool("iverilog"), "-g2012", "-o", str(d / "tb.vvp"), str(d / "tb.v"), str(d / "aes128.v"),
                    *map(str, verilog_files())], check=True, capture_output=True, text=True)

    def run(bench):
        (d / "ops.txt").write_text("\n".join(bench.ops) + "\n")
        out = subprocess.run([find_tool("vvp"), "-n", str(d / "tb.vvp")], cwd=d, check=True, capture_output=True, text=True).stdout
        return [l.split() for l in out.splitlines() if l[:2] in ("R ", "W ")]
    return run


def read_results(lines):
    """Split the trace into (wait cycles list, result blocks list)."""
    waits = [int(x[1]) for x in lines if x[0] == "W"]
    reads = [int(x[1], 16) for x in lines if x[0] == "R"]
    return waits, reads


def test_fips_and_cycles(sim):
    b = Bench()
    b.rd(ID); b.wait(ST_READY)                      # idle after reset
    k, p, c = FIPS_C1
    b.key(k); b.wr(CTRL, CTRL_INIT); b.wait(ST_READY)          # key expansion time
    b.block(p); b.wr(CTRL, CTRL_NEXT); b.wait(ST_VALID)        # block time
    b.result(); b.rd(STATUS)
    b.block(FIPS_B[1]); b.key(FIPS_B[0]); b.wr(CTRL, CTRL_INIT | CTRL_NEXT); b.wait(ST_VALID)   # queued
    b.result()
    lines = sim(b)
    waits, reads = read_results(lines)
    assert reads[0] == AES_ID
    assert waits[0] == 0
    t_init, t_next, t_both = waits[1:4]
    assert unwords(reads[1:5]) == c, unwords(reads[1:5]).hex()
    assert reads[5] == ST_READY | ST_VALID
    assert unwords(reads[6:10]) == FIPS_B[2]
    # byte order the firmware relies on: word 0 of the FIPS C.1 result is bytes 69 c4 e0 d8 -> 0xd8e0c469
    assert reads[1] == 0xD8E0C469
    print(f"\nclocks: INIT -> READY {t_init}, NEXT -> VALID {t_next}, INIT|NEXT -> VALID {t_both}")
    assert t_init < 64 and t_next < 64


def test_random_vectors(sim):
    r = random.Random(1)
    b, want = Bench(), []
    key = None
    for i in range(200):
        if key is None or i % 4 == 0:                # new key every fourth vector, same key in between
            key = r.randbytes(16)
            b.key(key); b.wr(CTRL, CTRL_INIT)
        p = r.randbytes(16)
        b.block(p); b.wr(CTRL, CTRL_NEXT); b.wait(ST_VALID); b.result()
        want.append(aes128_encrypt(key, p))
    waits, reads = read_results(sim(b))
    got = [unwords(reads[4 * i:4 * i + 4]) for i in range(200)]
    bad = [i for i in range(200) if got[i] != want[i]]
    assert not bad, f"{len(bad)} of 200 differ, first {bad[0]}"
    assert len(set(waits)) <= 2                       # constant time per block (+ queued key expansion)


def test_result_cleared_and_ctrl_while_busy(sim):
    """A NEXT written while the core is busy is queued, not lost; RESULT reads 0 while not VALID."""
    r = random.Random(2)
    k, p1 = r.randbytes(16), r.randbytes(16)
    b = Bench()
    b.key(k); b.wr(CTRL, CTRL_INIT); b.wait(ST_READY)
    b.block(p1); b.wr(CTRL, CTRL_NEXT); b.idle(5)
    b.wr(CTRL, CTRL_NEXT)                             # second NEXT while busy: queued
    b.rd(STATUS); b.rd(RESULT0)
    b.wait(ST_VALID); b.result()
    waits, reads = read_results(sim(b))
    assert reads[0] == 0 and reads[1] == 0
    assert unwords(reads[2:6]) == aes128_encrypt(k, p1)   # same BLOCK twice: E(p1)
