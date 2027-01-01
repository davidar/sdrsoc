# SPDX-License-Identifier: MIT
"""fwpatch.py and fwreadback.py on made-up and recorded cell lists (no Vivado, no prjxray)."""
import os

import pytest

from sdrsoc import fwpatch as FP, fwreadback as RB
from sdrsoc.soc import load_firmware

HERE = os.path.dirname(os.path.abspath(__file__))


def cells_1bit():
    """64 RAMB36 cells, 32K x 1 each, two address ranges (the shape of a 64K x 32 RAM in width-1 primitives)."""
    out = []
    for r, (a0, a1) in enumerate(((0, 32767), (32768, 65535))):
        for b in range(32):
            out.append({"name": "top/soc/ram_reg_%d_%d" % (r, b), "LOC": "RAMB36_X%dY%d" % (b % 4, r * 8 + b // 4),
                        "PRIMITIVE_TYPE": "BMEM.bram.RAMB36E1", "ram_addr_begin": str(a0),
                        "ram_addr_end": str(a1), "ram_slice_begin": str(b), "ram_slice_end": str(b),
                        "bram_addr_begin": "", "bram_addr_end": "", "bram_slice_begin": "", "bram_slice_end": ""})
    return out


def write_cells(path, cells):
    with open(path, "w") as f:
        f.write("# fwpatch_cells.tcl 2026.1 part xc7k325tffg676-2 cells %d\n" % len(cells))
        for c in cells:
            f.write("CELL %s %s\n" % (c["name"], " ".join("%s %s" % (k, v or "{}") for k, v in c.items() if k != "name")))


def test_cells_round_trip_and_mmi_lanes(tmp_path):
    p = tmp_path / "cells.txt"; write_cells(p, cells_1bit())
    hdr, cl = FP.parse_cells(str(p))
    assert hdr["part"] == "xc7k325tffg676-2" and len(cl) == 64 and cl[0]["ram_slice_end"] == "0" and cl[0]["bram_addr_begin"] == ""
    assert FP.cell_slice(cl[0]) == (0, 32767, 0, 0)
    mmi = FP.mmi_text(cl, hdr["part"])
    assert mmi.count("<BusBlock>") == 2 and mmi.count("<BitLane ") == 64
    assert '<AddressSpace Name="soc_ram" Begin="0" End="262143">' in mmi
    assert '<AddressRange Begin="32768" End="65535"/>' in mmi and 'Placement="X3Y15"' in mmi
    # lanes in a block: MSB first
    blk = mmi.split("<BusBlock>")[1]
    assert blk.index('MSB="31"') < blk.index('MSB="0"')


@pytest.mark.parametrize("drop", ["bit", "range"])
def test_mmi_refuses_cells_that_do_not_tile_the_ram(drop):
    cl = cells_1bit()
    if drop == "bit": cl = [c for c in cl if c["name"] != "top/soc/ram_reg_1_7"]
    else: cl = [c for c in cl if not c["name"].startswith("top/soc/ram_reg_1_")]
    with pytest.raises(SystemExit):
        FP.mmi_text(cl, "xc7k325tffg676-2")


def test_mmi_refuses_an_unplaced_cell():
    cl = cells_1bit(); cl[3]["LOC"] = ""
    with pytest.raises(SystemExit):
        FP.mmi_text(cl, "p")


def test_a_real_cell_list_gives_two_blocks_of_32_one_bit_lanes():
    """A list Vivado 2026.1 wrote for a routed Kintex-7 design with the 64K-word RAM (the hierarchy above `soc` renamed):
    64 RAMB36, ram_* set, bram_* empty."""
    hdr, cl = FP.parse_cells(os.path.join(HERE, "data", "soc_ram_cells_k325.txt"))
    assert len(cl) == 64 and hdr["part"] == "xc7k325tffg676-2"
    mmi = FP.mmi_text(cl, hdr["part"])
    assert mmi.count("<BusBlock>") == 2 and mmi.count('MemType="RAMB32"') == 64
    assert '<BitLane MemType="RAMB32" Placement="X5Y12">' in mmi            # ram_reg_0_0_0: bit 0, addresses 0-32767


def test_bram_props_win_over_ram_props():
    c = dict(cells_1bit()[0], bram_addr_begin="0", bram_addr_end="4095", bram_slice_begin="0", bram_slice_end="7")
    assert FP.cell_slice(c) == (0, 4095, 0, 7)


def test_firmware_words_pad_to_the_whole_ram_and_mem_text(tmp_path):
    fw = tmp_path / "fw.bin"; fw.write_bytes(bytes([1, 2, 3, 4, 5, 6]))
    w = FP.firmware_words(str(fw))
    assert len(w) == 65536 and w[:3] == [0x04030201, 0x0605, 0]
    t = FP.mem_text(w).splitlines()
    assert t[0] == "@00000000" and t[1] == "04030201" and t[2] == "00000605" and len(t) == 65537
    big = tmp_path / "big.bin"; big.write_bytes(b"\0" * (4 * 65536 + 4))
    with pytest.raises(SystemExit):
        FP.firmware_words(str(big))


def _bit(payload, fields=(("a", b"top;COMPRESS=TRUE\0"), ("b", b"7k325tffg676\0"), ("c", b"2026/12/25\0"), ("d", b"05:28:00\0"))):
    h = (9).to_bytes(2, "big") + bytes.fromhex("0ff00ff00ff00ff000") + (1).to_bytes(2, "big")
    for k, v in fields: h += k.encode() + len(v).to_bytes(2, "big") + v
    return h + b"e" + len(payload).to_bytes(4, "big") + payload


def test_bit_payload_is_the_bin():
    pay = b"\xff" * 16 + bytes.fromhex("aa995566") + b"\x01\x02"
    f, p = FP.bit_payload(_bit(pay))
    assert p == pay and f["a"].startswith("top") and f["d"] == "05:28:00"
    with pytest.raises(ValueError):
        FP.bit_payload(_bit(pay)[:-1])


def test_mmi_and_mem_subcommands(tmp_path):
    p = tmp_path / "cells.txt"; write_cells(p, cells_1bit())
    fw = tmp_path / "fw.bin"; fw.write_bytes(b"\x13\0\0\0" * 4)
    for sub, inp, out in (("mmi", p, tmp_path / "x.mmi"), ("mem", fw, tmp_path / "x.mem")):
        assert FP.main([sub, str(inp), "--out", str(out)]) == 0 and out.exists()
    assert (tmp_path / "x.mem").read_text().splitlines()[1] == "00000013"


@pytest.mark.parametrize("layout", ["even-odd", "halves"])
def test_readback_words_from_halves_round_trip(layout):
    """bram-readback: words written into halves under a layout read back only under that layout."""
    cl = cells_1bit()
    tiles = {c["LOC"]: "BRAM_L_T%s" % c["LOC"][7:] for c in cl}
    import random
    rnd = random.Random(1)
    fw = [rnd.getrandbits(32) for _ in range(300)] + [0] * (65536 - 300)
    halves = {}
    for c in cl:
        a0, _, b, _ = FP.cell_slice(c)
        bits = 0
        for o in range(32768):
            if (fw[a0 + o] >> b) & 1: bits |= 1 << o
        t = tiles[c["LOC"]]
        if layout == "halves":
            halves[(t, 0)], halves[(t, 1)] = bits & ((1 << 16384) - 1), bits >> 16384
        else:
            y0 = y1 = 0
            for j in range(16384):
                y0 |= ((bits >> (2 * j)) & 1) << j; y1 |= ((bits >> (2 * j + 1)) & 1) << j
            halves[(t, 0)], halves[(t, 1)] = y0, y1
    other = "halves" if layout == "even-odd" else "even-odd"
    assert RB.compare(RB.words_from(halves, cl, tiles, layout), fw) == []
    assert RB.compare(RB.words_from(halves, cl, tiles, other), fw) != []


def test_read_fasm_parses_init_lines(tmp_path):
    f = tmp_path / "x.fasm"
    f.write_text("BRAM_L_X6Y150.RAMB18_Y1.INIT_01[2:0] = 3'b101\nBRAM_L_X6Y150.RAMB18_Y1.INITP_00[0:0] = 1'b1\n"
                 "CLBLM_L_X8Y10.SLICEM_X0.ALUT.INIT[63:0] = 64'b1\n")
    h = RB.read_fasm(str(f))
    assert h == {("BRAM_L_X6Y150", 1): 0b101 << 256}


def test_firmware_words_are_the_generated_ram(tmp_path):
    """The words a patch writes are the ones soc.py puts into the RAM when the design is generated with the firmware."""
    fw = tmp_path / "fw.bin"; fw.write_bytes(bytes(range(1, 23)))
    gen = load_firmware(fw, 64)
    assert FP.firmware_words(str(fw), 64) == gen + [0] * (64 - len(gen))


def test_patch_with_updatemem_replaced(tmp_path, monkeypatch):
    """patch() end to end with updatemem replaced by a stand-in that rewrites the payload (no Vivado)."""
    bit = tmp_path / "in.bit"; bit.write_bytes(_bit(b"\xff" * 8 + bytes.fromhex("aa995566") + b"A" * 16))
    cells = tmp_path / "cells.txt"; write_cells(cells, cells_1bit())
    fw = tmp_path / "fw.bin"; fw.write_bytes(b"\x13\0\0\0" * 4)
    seen = {}

    def fake_updatemem(mmi, mem, bit_in, bit_out, cwd, vivado):
        seen["mmi"] = open(mmi).read(); seen["mem"] = open(mem).read().splitlines()
        _, pay = FP.bit_payload(open(bit_in, "rb").read())
        open(bit_out, "wb").write(_bit(pay.replace(b"A", b"B")))
    monkeypatch.setattr(FP, "updatemem", fake_updatemem)
    assert FP.main(["patch", str(bit), str(fw), "--cells", str(cells), "--out", str(tmp_path / "new.bit")]) == 0
    assert (tmp_path / "new.bin").read_bytes().endswith(b"B" * 16)
    assert seen["mem"][1] == "00000013" and len(seen["mem"]) == 65537 and seen["mmi"].count("<BitLane ") == 64
    assert 'Val="xc7k325tffg676-2"' in seen["mmi"]
    assert not [n for n in os.listdir(tmp_path) if n.startswith("fwpatch-")]          # the work directory is removed


def test_patch_refuses_an_output_over_an_input(tmp_path, monkeypatch):
    """NEW.bin goes beside NEW.bit: a firmware called NEW.bin would be written over."""
    bit = tmp_path / "in.bit"; bit.write_bytes(_bit(b"\xff" * 8))
    cells = tmp_path / "cells.txt"; write_cells(cells, cells_1bit())
    fw = tmp_path / "new.bin"; fw.write_bytes(b"\x13\0\0\0")
    monkeypatch.setattr(FP, "updatemem", lambda *a: pytest.fail("updatemem ran"))
    with pytest.raises(SystemExit, match="write over the input"):
        FP.main(["patch", str(bit), str(fw), "--cells", str(cells), "--out", str(tmp_path / "new.bit")])
    assert fw.read_bytes() == b"\x13\0\0\0"


def test_device_of_part():
    assert RB.device_of("xc7k325tffg676-2") == "xc7k325t" and RB.device_of("xc7a100tcsg324-1") == "xc7a100t"
    assert RB.device_of("xc7z020clg400-1") == "xc7z020"
