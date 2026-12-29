# SPDX-License-Identifier: MIT
"""The SoC's interface to its firmware and to host tools: iface.rdl, read at import (the parsed file is cached: regmap/source.py). No
Amaranth here. soc.py and otrcp_regs.py take their numbers from this.

    REG["TMR_CMP"].address(), REG["RXC_STATUS"].decode(word), offsets("sys", "tmr"), VERSION
    python -m sdrsoc.iface          the map as text, a line per register
    python -m sdrsoc.iface h        the addresses and interrupt bits as a C header
"""
from pathlib import Path

from . import regmap

MAP = regmap.load(Path(__file__).resolve().parent / "iface.rdl", "sdrsoc")
VERSION = MAP.interface_version
IO_BASE = MAP.windows["sys"].base
REG = {r.name: r for r in MAP.registers()}
assert len(REG) == len(MAP.registers()), "a register's name is its name in C: it may occur once"
IRQ = {f.name: f.lo for f in REG["IRQ_PEND"].fields.values()}           # bit numbers


def page(window): return (MAP.windows[window].base - IO_BASE) >> 12
def offset(name): return REG[name].address() - IO_BASE
def bits(reg, field): return REG[reg].fields[field].bits
def shift(reg, field): return REG[reg].fields[field].lo


def offsets(*windows):
    """{name: offset from IO_BASE} of these windows, in the order of the addresses. The names are those that soc.py uses: X_* as they
    are, the others with SOC_."""
    return {r.name if r.name.startswith("X_") else "SOC_" + r.name: offset(r.name) for w in windows for r in MAP.registers(w)}


def regs_map_h():
    """The text of a C header with every register's offset and the interrupt bits, without page 9 and its bits (16 and up), whose
    header otrcp_regs.py makes. For now nothing includes it: regs.h is written by hand, and tests/test_headers.py compares the two."""
    out = ["/* SPDX-License-Identifier: MIT */", "/* Generated from the SoC's register description (gateware/sdrsoc/iface.rdl). Offsets from SOC_MMIO_BASE. */",
           "#ifndef SDRSOC_REGS_MAP_H", "#define SDRSOC_REGS_MAP_H", "#define %-28s %d" % ("SOC_IFACE_VERSION", VERSION)]
    for w in (w for w in MAP.windows if w != "otr"):
        out += ["", "/* %s */" % MAP.windows[w].desc]
        for r in MAP.registers(w): out.append("#define %-28s 0x%04X" % ("SOC_" + r.name, offset(r.name)))
        if w == "sys": out += ["#define %-28s (1u << %d)" % ("  SOC_" + f.name, f.lo) for f in REG["IRQ_PEND"].fields.values() if f.width == 1 and f.lo < 16]
    return "\n".join(out + ["#endif", ""])


def text():
    return "\n".join("0x%04X %-2s %-20s %s" % (offset(r.name), r.access, r.name + ("[%d]" % r.n if r.n > 1 else ""),
        " ".join("%s[%s]" % (f.name, f.lo if f.width == 1 else "%d:%d" % (f.hi, f.lo)) for f in r.fields.values())) for r in MAP.registers())


if __name__ == "__main__":
    import sys
    sys.stdout.write(regs_map_h() if sys.argv[1:] == ["h"] else text() + "\n")
