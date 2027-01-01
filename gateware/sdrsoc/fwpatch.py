#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Put another firmware into a finished Xilinx 7-series bitstream without synthesis: a memory map (.mmi) for the SoC's
RAM, made from the placed design, and Vivado's updatemem.

    python -m sdrsoc.fwpatch cells ROUTED.dcp --out CELLS.txt [--vivado CMD] [--pattern '*/soc/ram*']
    python -m sdrsoc.fwpatch patch IN.bit FIRMWARE.bin --cells CELLS.txt --out NEW.bit [--vivado CMD] [--keep DIR]
    python -m sdrsoc.fwpatch mmi CELLS.txt --out soc_ram.mmi          the memory map alone (no Vivado)
    python -m sdrsoc.fwpatch mem FIRMWARE.bin --out fw.mem            updatemem's data file alone

The SoC's RAM (soc.py: Memory(shape=32, depth=ram_words)) becomes block RAM whose initial contents are the firmware,
so a firmware change is otherwise a new netlist and a full implementation run. updatemem rewrites block RAM contents in
a bitstream in seconds, but needs a .mmi that says which primitive holds which bits of which addresses. Vivado's
write_mem_info is documented for MicroBlaze and Zynq designs; for a RAM inferred from plain HDL this makes the file
from the properties Vivado's synthesis leaves on every block RAM it infers:

  cells   runs fwpatch_cells.tcl in Vivado on a routed checkpoint: one line per RAMB primitive of the RAM with its
          placement (LOC) and the bram_* / ram_* properties (address range and data bits of the HDL array it holds).
          A build script can source the Tcl file after route_design and call `socram_cells <file>` instead.
  mmi     one BusBlock per address range, one BitLane per primitive. Refuses unless the primitives cover every
          address and bit of the RAM exactly once.
  mem     the firmware as 32-bit words for the whole RAM (the firmware, then zeros), so a shorter firmware also
          clears the tail of the one before.
  patch   both, then `updatemem -meminfo ... -data ... -proc soc_ram -bit IN.bit -out NEW.bit -force`, and NEW.bin
          beside NEW.bit (the .bit without its header: the bytes write_bitstream -bin_file writes).

updatemem is run directly when it is on PATH; otherwise through `--vivado CMD -mode batch` with a one-line Tcl that
execs it, which is what a Vivado that lives in a container needs. The patched bitstream is the same gateware with
other RAM contents. fwreadback.py reads the firmware back out of a bitstream with a different decoder, as a check that
does not trust updatemem.

A design generated with an all-zero RAM plus this step gives a netlist, and so a synthesis result, that does not
depend on the firmware at all.

Prior art: updatemem and the .mmi format are AMD's (UG1580). f4pga-xc7-bram-patch patches the INIT lines of a FASM
file from prjxray and needs no Vivado at all, at the price of a FASM round trip of the whole bitstream; it is the
route to take in a fully open flow. This module, apart from `cells` and the updatemem call, is standard library only.
"""
import argparse, os, re, shutil, subprocess, sys, tempfile, time

HERE = os.path.dirname(os.path.abspath(__file__))
RAM_WORDS = 65536                 # soc.Soc's default ram_words
PROC = "soc_ram"                  # the .mmi's processor / instance name (updatemem -proc)
CELLS_TCL = os.path.join(HERE, "fwpatch_cells.tcl")


# ---- firmware -> words -> .mem -----------------------------------------------------------------------------------
def firmware_words(path, words=RAM_WORDS):
    """soc.load_firmware without Amaranth, padded with zeros to the whole RAM: what the RAM holds at power-up when the
    design was generated with this firmware."""
    if path.endswith(".hex"):
        with open(path) as f: w = [int(x, 16) for x in f.read().split()]
    else:
        with open(path, "rb") as f: b = f.read()
        b += b"\0" * (-len(b) % 4)
        w = [int.from_bytes(b[k:k + 4], "little") for k in range(0, len(b), 4)]
    if len(w) > words: raise SystemExit("fwpatch: %s is %d words > RAM %d" % (path, len(w), words))
    return w + [0] * (words - len(w))


def mem_text(words):
    """updatemem's .mem: one @ address (byte address 0) then one 32-bit word per line, ascending."""
    return "@00000000\n" + "".join("%08X\n" % x for x in words)


# ---- cells -> .mmi -----------------------------------------------------------------------------------------------
def parse_cells(path):
    """fwpatch_cells.tcl's output -> (header dict, [cell dicts])."""
    hdr, cells = {}, []
    with open(path) as f:
        for ln in f:
            ln = ln.strip()
            if ln.startswith("#"):
                m = re.search(r"part (\S+)", ln)
                if m: hdr["part"] = m.group(1)
                continue
            if not ln.startswith("CELL "): continue
            tok = ln.split()
            c = {"name": tok[1]}
            rest = tok[2:]
            # values are single words (Tcl list of a property value with no spaces) or {} for empty
            i = 0
            while i + 1 < len(rest):
                v = rest[i + 1]
                c[rest[i]] = "" if v == "{}" else v
                i += 2
            cells.append(c)
    return hdr, cells


def _int(c, k):
    v = c.get(k, "")
    if v == "": raise SystemExit("fwpatch: cell %s has no %s (not an inferred memory?)" % (c["name"], k))
    return int(v)


def cell_slice(c):
    """(addr_begin, addr_end, bit_begin, bit_end) of the HDL array a primitive holds: Vivado's bram_* properties when
    set, else ram_* (seen on a Kintex-7 with Vivado 2026.1: bram_* empty, ram_addr 0-32767 / 32768-65535 and ram_slice
    b-b on each of 64 RAMB36, a LOWER/UPPER cascade pair per bit)."""
    p = "bram_" if c.get("bram_addr_begin", "") != "" else "ram_"
    return _int(c, p + "addr_begin"), _int(c, p + "addr_end"), _int(c, p + "slice_begin"), _int(c, p + "slice_end")


MEMTYPE = {"RAMB36E1": "RAMB32", "RAMB18E1": "RAMB16"}   # updatemem names them by data bits ("Valid type is RAMB32")


def mmi_text(cells, part, word_bits=32, words=RAM_WORDS):
    """The .mmi for the RAM: BusBlocks by address range, each a set of BitLanes covering bits word_bits-1..0.
    Checks that the cells tile the whole array exactly once (every address x bit), else refuses."""
    blocks = {}
    for c in cells:
        a0, a1, s0, s1 = cell_slice(c)
        loc = c.get("LOC", "")
        m = re.match(r"RAMB(36|18)_(X\d+Y\d+)$", loc)
        if not m: raise SystemExit("fwpatch: cell %s LOC %r is not a placed RAMB site" % (c["name"], loc))
        mt = MEMTYPE.get(c.get("PRIMITIVE_TYPE", "").split(".")[-1], {"36": "RAMB32", "18": "RAMB16"}[m.group(1)])
        blocks.setdefault((a0, a1), []).append((s1, s0, mt, m.group(2), c["name"]))
    # coverage: every (address range, bit) once, ranges contiguous from 0 to words-1
    ranges = sorted(blocks)
    nxt = 0
    for a0, a1 in ranges:
        if a0 != nxt: raise SystemExit("fwpatch: address ranges do not tile the RAM (gap/overlap at %d, range %d-%d)" % (nxt, a0, a1))
        nxt = a1 + 1
        bits = []
        for s1, s0, *_ in blocks[(a0, a1)]: bits += list(range(s0, s1 + 1))
        if sorted(bits) != list(range(word_bits)):
            raise SystemExit("fwpatch: range %d-%d does not cover bits 0-%d exactly once: %s" % (a0, a1, word_bits - 1, sorted(bits)))
    if nxt != words: raise SystemExit("fwpatch: cells cover %d words, RAM has %d" % (nxt, words))
    nbytes = words * word_bits // 8
    out = ['<?xml version="1.0" encoding="UTF-8"?>', '<MemInfo Version="1" Minor="0">',
           '  <Processor Endianness="Little" InstPath="%s">' % PROC,
           '    <AddressSpace Name="%s" Begin="0" End="%d">' % (PROC, nbytes - 1)]
    for a0, a1 in ranges:
        out.append("      <BusBlock>")
        for s1, s0, mt, xy, name in sorted(blocks[(a0, a1)], reverse=True):
            out += ['        <BitLane MemType="%s" Placement="%s">' % (mt, xy),
                    '          <DataWidth MSB="%d" LSB="%d"/>' % (s1, s0),
                    '          <AddressRange Begin="%d" End="%d"/>' % (a0, a1),
                    '          <Parity ON="false" NumBits="0"/>',
                    "        </BitLane>"]
        out.append("      </BusBlock>")
    out += ["    </AddressSpace>", "  </Processor>", "  <Config>",
            '    <Option Name="Part" Val="%s"/>' % part, "  </Config>",
            "  <DRC>", '    <Rule Name="RDADDRCHANGE" Val="false"/>', "  </DRC>", "</MemInfo>", ""]
    return "\n".join(out)


# ---- bitstream file ------------------------------------------------------------------------------------------------
def bit_payload(data):
    """A Xilinx .bit -> (header fields {a..d}, configuration bytes = field e). The .bin write_bitstream -bin_file
    writes is exactly field e."""
    n = int.from_bytes(data[0:2], "big"); p = 2 + n
    if int.from_bytes(data[p:p + 2], "big") != 1: raise ValueError("not a .bit file (header)")
    p += 2; f = {}
    while p < len(data):
        k = chr(data[p]); p += 1
        if k == "e":
            ln = int.from_bytes(data[p:p + 4], "big"); p += 4
            if p + ln != len(data): raise ValueError(".bit: field e length %d vs %d bytes left" % (ln, len(data) - p))
            return f, data[p:p + ln]
        ln = int.from_bytes(data[p:p + 2], "big"); p += 2
        f[k] = data[p:p + ln].rstrip(b"\0").decode(errors="replace"); p += ln
    raise ValueError(".bit: no data field")


# ---- Vivado / updatemem ------------------------------------------------------------------------------------------
def dump_cells(dcp, out, vivado="vivado", pattern=None):
    """Vivado once on a routed checkpoint: fwpatch_cells.tcl -> out. The Tcl file is copied beside `out` first, for a
    Vivado that only sees some directories."""
    cwd = os.path.dirname(os.path.abspath(out)) or "."
    tcl = os.path.join(cwd, "fwpatch_cells.tcl")
    if os.path.abspath(CELLS_TCL) != os.path.abspath(tcl): shutil.copy(CELLS_TCL, tcl)
    argv = [vivado, "-mode", "batch", "-nojournal", "-nolog", "-source", tcl, "-tclargs", os.path.abspath(dcp),
            os.path.abspath(out)] + ([pattern] if pattern else [])
    rc = subprocess.run(argv, cwd=cwd).returncode
    if rc or not os.path.exists(out): raise SystemExit("fwpatch: Vivado's cell dump failed (exit %s)" % rc)


def _run_tool(argv, cwd, vivado):
    """Run a tool of the Vivado installation: directly when it is on PATH, else through `vivado -mode batch -source` of
    a one-line Tcl that execs it."""
    if shutil.which(argv[0]):
        return subprocess.run(argv, cwd=cwd).returncode
    tcl = os.path.join(cwd, "fwpatch_exec.tcl")
    with open(tcl, "w") as f:
        f.write("set rc [catch {exec %s >@stdout 2>@stderr} err]\nif {$rc} { puts \"exec failed: $err\"; exit 1 }\nexit 0\n"
                % " ".join("{%s}" % a for a in argv))
    return subprocess.run([vivado, "-mode", "batch", "-nojournal", "-nolog", "-source", tcl], cwd=cwd).returncode


def updatemem(mmi, mem, bit_in, bit_out, cwd, vivado="vivado"):
    if os.path.exists(bit_out): os.remove(bit_out)                          # success = updatemem wrote it anew
    rc = _run_tool(["updatemem", "-meminfo", os.path.abspath(mmi), "-data", os.path.abspath(mem), "-proc", PROC,
                    "-bit", os.path.abspath(bit_in), "-out", os.path.abspath(bit_out), "-force"], cwd, vivado)
    if rc or not os.path.exists(bit_out): raise SystemExit("fwpatch: updatemem failed (exit %s)" % rc)


def patch(bit_in, firmware, cells, bit_out, words=RAM_WORDS, part=None, vivado="vivado", keep=None):
    """IN.bit + firmware -> NEW.bit and NEW.bin; returns the .bin's path."""
    if not bit_out.endswith(".bit"): raise SystemExit("fwpatch: --out names a .bit (the .bin goes beside it)")
    hdr, cl = parse_cells(cells)
    if not cl: raise SystemExit("fwpatch: %s lists no RAM cells" % cells)
    part = part or hdr.get("part")
    if not part: raise SystemExit("fwpatch: %s names no part; give --part" % cells)
    bit_out = os.path.abspath(bit_out)
    clash = [p for p in (bit_in, firmware, cells) if os.path.abspath(p) in (bit_out, bit_out[:-4] + ".bin")]
    if clash: raise SystemExit("fwpatch: --out %s would write over the input %s (NEW.bin goes beside NEW.bit)" % (bit_out, clash[0]))
    tmp = os.path.abspath(keep) if keep else tempfile.mkdtemp(prefix="fwpatch-", dir=os.path.dirname(bit_out))
    os.makedirs(tmp, exist_ok=True)
    mmi = os.path.join(tmp, "soc_ram.mmi"); mem = os.path.join(tmp, "soc_fw.mem")
    with open(mmi, "w") as f: f.write(mmi_text(cl, part, words=words))
    with open(mem, "w") as f: f.write(mem_text(firmware_words(firmware, words)))
    t0 = time.time()
    updatemem(mmi, mem, bit_in, bit_out, tmp, vivado)
    with open(bit_out, "rb") as f: _, payload = bit_payload(f.read())
    out_bin = bit_out[:-4] + ".bin"
    with open(out_bin, "wb") as f: f.write(payload)
    if not keep: shutil.rmtree(tmp, ignore_errors=True)
    print("fwpatch: %s + %s -> %s and .bin (%.0f s)" % (bit_in, firmware, bit_out, time.time() - t0))
    return out_bin


def main(argv=None):
    ap = argparse.ArgumentParser(prog="python -m sdrsoc.fwpatch", description=__doc__.split("\n")[0])
    sp = ap.add_subparsers(dest="cmd", required=True)
    p = sp.add_parser("cells", help="list the RAM's block RAM cells of a routed checkpoint (runs Vivado)")
    p.add_argument("dcp"); p.add_argument("--out", required=True); p.add_argument("--vivado", default="vivado")
    p.add_argument("--pattern", default=None, help="cell name pattern (default */soc/ram*)")
    p = sp.add_parser("mmi", help="the memory map from a cell list")
    p.add_argument("cells"); p.add_argument("--out", required=True); p.add_argument("--part", default=None)
    p.add_argument("--words", type=int, default=RAM_WORDS)
    p = sp.add_parser("mem", help="updatemem's data file from a firmware")
    p.add_argument("firmware"); p.add_argument("--out", required=True); p.add_argument("--words", type=int, default=RAM_WORDS)
    p = sp.add_parser("patch", help="a bitstream with another firmware (runs updatemem)")
    p.add_argument("bit"); p.add_argument("firmware"); p.add_argument("--cells", required=True)
    p.add_argument("--out", required=True, help="the new .bit; the .bin is written beside it")
    p.add_argument("--part", default=None); p.add_argument("--words", type=int, default=RAM_WORDS)
    p.add_argument("--vivado", default="vivado"); p.add_argument("--keep", default=None, help="keep the .mmi and .mem here")
    a = ap.parse_args(argv)
    if a.cmd == "cells":
        dump_cells(a.dcp, a.out, a.vivado, a.pattern)
    elif a.cmd == "mmi":
        hdr, cl = parse_cells(a.cells)
        part = a.part or hdr.get("part")
        if not part: raise SystemExit("fwpatch: %s names no part; give --part" % a.cells)
        with open(a.out, "w") as f: f.write(mmi_text(cl, part, words=a.words))
    elif a.cmd == "mem":
        with open(a.out, "w") as f: f.write(mem_text(firmware_words(a.firmware, a.words)))
    else:
        patch(a.bit, a.firmware, a.cells, a.out, a.words, a.part, a.vivado, a.keep)
    return 0


if __name__ == "__main__":
    sys.exit(main())
