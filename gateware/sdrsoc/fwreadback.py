#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Read the SoC RAM's contents back out of a Xilinx 7-series bitstream with prjxray, and compare them with a firmware.

    python -m sdrsoc.fwreadback IMAGE.bin|IMAGE.fasm CELLS.txt FIRMWARE.bin [--calibrate REF.bin REF_FW.bin]
                                [--max-differ N] [--xray DIR] [--db DIR] [--fasm-out FILE] [--layout even-odd|halves]

The independent check for fwpatch.py: updatemem wrote the bitstream, this reads it with a different decoder
(Project X-Ray's bit2fasm and database). bit2fasm gives every BRAM tile's two RAMB18 halves as INIT_00..3F (256 bits
each); the RAM's cells (fwpatch_cells.tcl) say which site, address range and data bits of the RAM each RAMB36 holds.
The RAMB36 INIT bit k (the k-th bit of Vivado's INIT_00..7F; address offset o at slice width w is bit o * w + b)
lives in one of the two halves; which one is the `layout`: even-odd (k even -> Y0 bit k/2, odd -> Y1) or halves
(k < 16384 -> Y0). --calibrate picks it from a reference bitstream whose firmware is known (one Vivado wrote with the
firmware generated in): it refuses unless one layout is near-exact and the other far off, and it prints how many words
the decoder reads wrong in that reference.

A known residue, cause not found: on the one design this was used on (a Kintex-7 325T, 64 RAMB36) this route reads a
few bits as 0 that the bitstream holds as 1: 3 to 7 bits in 3 to 6 words of 65536, in images Vivado wrote as well as in
patched ones. They are not fixed positions: an all-ones RAM reads back whole, and with two firmwares the misread words
were the same values at their new addresses. That the bitstream is right was shown the other way: clearing one such
bit in the firmware and patching again changes one data bit of the bitstream (and its CRC). So a difference of a few
words is not by itself a wrong image, and a large one (a wrong firmware differs in tens of thousands of words) is.
--max-differ N accepts up to N differing words, always listed; the default is 0.

Exit 0: every word of the RAM equals the firmware (zero padded to the RAM's size), or at most --max-differ words
differ. Exit 1: more mismatches, the first ones listed. RAMB36 primitives only, which is what a 64K x 32 RAM becomes.
"""
import argparse, json, os, re, subprocess, sys

from . import fwpatch as FP

FASM_RE = re.compile(r"^(BRAM_[LR]_X\d+Y\d+)\.RAMB18_Y([01])\.INIT(P?)_([0-9A-F]{2})\[(\d+):0\] = \d+'b([01]+)$")


def device_of(part):
    """xc7k325tffg676-2 -> xc7k325t (the database's directory for the device)."""
    m = re.match(r"(xc7[a-z]+\d+t?)", part)
    if not m: raise SystemExit("fwreadback: cannot tell the device from part %r" % part)
    return m.group(1)


def bit2fasm(image, out, xray, db, part):
    """prjxray's bit2fasm on a .bin; writes out (FASM text)."""
    tool = os.path.join(xray, "utils", "bit2fasm.py")
    bitread = os.path.join(xray, "build", "tools", "bitread")
    with open(out, "w") as f:
        rc = subprocess.run([sys.executable, tool, "--db-root", db, "--part", part, "--bitread", bitread,
                             "--bits-file", out + ".bits", image], stdout=f).returncode
    if rc: raise SystemExit("fwreadback: bit2fasm failed (%d)" % rc)
    try: os.remove(out + ".bits")
    except OSError: pass


def read_fasm(path):
    """{(tile, y): int of 16384 data bits (INIT_00 bit 0 = bit 0)} for every BRAM half with an INIT line."""
    halves = {}
    with open(path) as f:
        for ln in f:
            if ".INIT" not in ln: continue
            m = FASM_RE.match(ln.strip())
            if not m or m.group(3): continue                                # INITP: the RAM uses no parity bits
            key = (m.group(1), int(m.group(2)))
            v = int(m.group(6), 2) << (256 * int(m.group(4), 16))
            halves[key] = halves.get(key, 0) | v
    return halves


def site_tiles(db, device):
    """{RAMB36 site: BRAM tile name} from the database's tilegrid."""
    with open(os.path.join(db, device, "tilegrid.json")) as f: tg = json.load(f)
    r = {}
    for tile, t in tg.items():
        for site in (t.get("sites") or {}):
            if site.startswith("RAMB36_"): r[site] = tile
    return r


def cell_bits(halves, tile, layout):
    """RAMB36 INIT bits (32768, as one int) of a tile from its two halves under a layout."""
    y0, y1 = halves.get((tile, 0), 0), halves.get((tile, 1), 0)
    if layout == "halves":
        return y0 | (y1 << 16384)
    out = 0
    for j in range(16384):
        if (y0 >> j) & 1: out |= 1 << (2 * j)
        if (y1 >> j) & 1: out |= 1 << (2 * j + 1)
    return out


def words_from(halves, cells, tiles, layout, nwords=FP.RAM_WORDS):
    """The RAM as 65536 words from decoded halves."""
    words = [0] * nwords
    for c in cells:
        a0, a1, s0, s1 = FP.cell_slice(c)
        w = s1 - s0 + 1
        bits = cell_bits(halves, tiles[c["LOC"]], layout)
        mask = (1 << w) - 1
        for o in range(a1 - a0 + 1):
            words[a0 + o] |= ((bits >> (o * w)) & mask) << s0
    return words


def compare(words, fw):
    bad = [(a, words[a], fw[a]) for a in range(len(fw)) if words[a] != fw[a]]
    return bad


def main(argv=None):
    ap = argparse.ArgumentParser(prog="python -m sdrsoc.fwreadback", description=__doc__.split("\n")[0])
    ap.add_argument("image"); ap.add_argument("cells"); ap.add_argument("firmware")
    ap.add_argument("--xray", default=os.environ.get("XRAY_DIR"), help="a built prjxray checkout (default $XRAY_DIR)")
    ap.add_argument("--db", default=None, help="the part family's database directory (default $XRAY_DATABASE_DIR/<family>)")
    ap.add_argument("--family", default="kintex7"); ap.add_argument("--part", default=None, help="default: the cell list's")
    ap.add_argument("--words", type=int, default=FP.RAM_WORDS)
    ap.add_argument("--calibrate", nargs=2, metavar=("REF", "REF_FW"), default=None)
    ap.add_argument("--max-differ", type=int, default=0, metavar="N",
                    help="accept up to N differing words (the decoder's residue; see the module text). Default 0")
    ap.add_argument("--layout", choices=("even-odd", "halves"), default=None)
    ap.add_argument("--fasm-out", default=None)
    a = ap.parse_args(argv)
    hdr, cells = FP.parse_cells(a.cells)
    part = a.part or hdr.get("part")
    db = a.db or os.path.join(os.environ.get("XRAY_DATABASE_DIR") or os.path.join(a.xray or "", "database"), a.family)
    if not part or not os.path.isdir(db): raise SystemExit("fwreadback: need a part and a prjxray database (--part, --db)")
    tiles = site_tiles(db, device_of(part))

    def load(img, out=None):
        if img.endswith(".fasm"): return read_fasm(img)
        out = out or (os.path.splitext(img)[0] + ".fasm")
        if not a.xray: raise SystemExit("fwreadback: %s is not FASM: --xray or $XRAY_DIR names prjxray" % img)
        bit2fasm(img, out, a.xray, db, part); return read_fasm(out)

    layout = a.layout
    if a.calibrate:
        ref = load(a.calibrate[0]); rfw = FP.firmware_words(a.calibrate[1], a.words)
        res = {}
        for lay in ("even-odd", "halves"):
            w = words_from(ref, cells, tiles, lay, a.words)
            res[lay] = (sum(bin(x ^ y).count("1") for x, y in zip(w, rfw)), w)
        for lay, (n, _) in res.items():
            print("fwreadback: calibration %s vs %s, layout %s: %d bits differ" % (a.calibrate[0], a.calibrate[1], lay, n))
        layout = min(res, key=lambda k: res[k][0])
        nbad = res[layout][0]
        if nbad > 64 or len(res) > 1 and min(n for k, (n, _) in res.items() if k != layout) < 1000:
            print("fwreadback: calibration does not single out one layout: refusing"); return 1
        # what is left in the reference is the decoder's residue (see the module text): it does not stay at these
        # addresses with another firmware, so it is reported, not masked
        rw = res[layout][1]
        for ad in range(len(rfw)):
            if rw[ad] != rfw[ad]: print("fwreadback:   reference residue @%05x: decodes %08x, firmware %08x" % (ad, rw[ad], rfw[ad]))
    layout = layout or "even-odd"
    h = load(a.image, a.fasm_out)
    fw = FP.firmware_words(a.firmware, a.words)
    words = words_from(h, cells, tiles, layout, a.words)
    bad = compare(words, fw)
    nz = sum(1 for x in fw if x)
    if bad:
        ok = len(bad) <= a.max_differ
        print("fwreadback: %s: %d of %d words differ from %s (layout %s; %s --max-differ %d); first: %s" % (
            a.image, len(bad), len(fw), a.firmware, layout, "within" if ok else "above", a.max_differ,
            ", ".join("@%05x %08x!=%08x" % b for b in bad[:8])))
        return 0 if ok else 1
    print("fwreadback: %s: all %d words equal %s (%d nonzero; layout %s, %d cells)" % (
        a.image, len(fw), a.firmware, nz, layout, len(cells)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
