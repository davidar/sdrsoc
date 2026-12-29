# SPDX-License-Identifier: MIT
"""What the firmware's C headers define, for host tools and tests: numbers, and the layouts of the messages that are C structs. SystemRDL
describes registers, not messages; these stay in the headers, beside the code that fills them in.

    health_pages()       the pages of vendor command 0xFFF6: [Struct, ...], by page number
    panic_record()       what a panic leaves in the last bytes of RAM: a Struct
    Struct.unpack(b)     {field: value} of little-endian bytes; fewer bytes give fewer fields, so older firmware can be read
"""
import re
from dataclasses import dataclass
from pathlib import Path

FIRMWARE = Path(__file__).resolve().parents[2] / "firmware"
CORESTAT = FIRMWARE / "include/sdrsoc/corestat.h"
TYPES = {"uint8_t": (1, False), "int8_t": (1, True), "uint16_t": (2, False), "int16_t": (2, True), "uint32_t": (4, False), "int32_t": (4, True)}


def numbers(text):
    """{name: value} of every #define with a plain number"""
    return {n: int(v, 0) for n, v in re.findall(r"^#define\s+(\w+)\s+(0x[0-9A-Fa-f]+|\d+)u?\b", text, re.M)}


def defines(path): return numbers(Path(path).read_text())


@dataclass(frozen=True)
class Struct:
    name: str
    fields: tuple                        # (name, bytes, signed), without padding: as the messages have them

    @property
    def names(self): return tuple(n for n, _w, _s in self.fields)
    @property
    def size(self): return sum(w for _n, w, _s in self.fields)

    def unpack(self, data):
        out, at = {}, 0
        for n, w, s in self.fields:
            if at + w > len(data): break
            out[n] = int.from_bytes(data[at:at + w], "little", signed=s); at += w
        return out


def struct(path, name):
    """`struct name` of the header, which may have members of the types in TYPES and nothing else"""
    t = re.sub(r"/\*.*?\*/", "", Path(path).read_text(), flags=re.S)
    m = re.search(r"^struct %s \{(.*?)\};" % re.escape(name), t, re.M | re.S)
    if not m: raise ValueError("%s: no struct %s" % (path, name))
    fields = []
    for d in filter(None, (x.strip() for x in m[1].split(";"))):
        ty, _, names = d.partition(" ")
        names = [n.strip() for n in names.split(",")]
        if ty not in TYPES or not all(n.isidentifier() for n in names): raise ValueError("%s: struct %s: cannot read %r" % (path, name, d))
        fields += [(n, *TYPES[ty]) for n in names]
    return Struct(name, tuple(fields))


def health_pages(path=CORESTAT): return [struct(path, "soc_cs_" + n) for n in ("core", "radio", "otrcp")]
def panic_record(path=CORESTAT): return struct(path, "soc_panic_rec")
