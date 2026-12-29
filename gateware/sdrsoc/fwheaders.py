# SPDX-License-Identifier: MIT
"""The firmware's generated headers. Its Makefile runs this, which needs Python 3.11 and systemrdl-compiler, not Amaranth.

    python -m sdrsoc.fwheaders DIR/otrcp_regs.h ...      writes each; the file's name says which it is
    radio()                                              {C name: value} of firmware/otrcp/radio.toml
    rfcat()                                              the same of firmware/src/rfcat.toml

regs_map.h has the registers of iface.rdl but for IO page 9; the hand-written regs.h includes it. otrcp_regs.h has those of page 9, and
the 802.15.4 radio's numbers (radio.toml). rfcat_limits.h has which GFSK frames the radio does not let through (rfcat.toml).
"""
import os, sys, tempfile
from pathlib import Path

FIRMWARE = Path(__file__).resolve().parents[2] / "firmware"
RADIO, RFCAT = FIRMWARE / "otrcp/radio.toml", FIRMWARE / "src/rfcat.toml"


def numbers(path, prefix):
    """{PREFIX_GROUP_KEY: value} of a file of tables; a list gives a name with _0, _1 ... for each of its values"""
    import tomllib
    with open(path, "rb") as f: t = tomllib.load(f)
    d = {}
    for group, values in t.items():
        for k, v in values.items():
            n = f"{prefix}_{group}_{k}".upper()
            d |= {f"{n}_{i}": x for i, x in enumerate(v)} if type(v) is list else {n: v}
    for n, v in d.items():
        if type(v) is not int or not 0 <= v < 1 << 32: raise ValueError(f"{path}: {n} = {v!r} is not an unsigned 32-bit number")
    return d


def radio(path=RADIO): return numbers(path, "SOC")


def rfcat(path=RFCAT): return numbers(path, "RFC")


def otrcp_regs_h():
    from . import otrcp_regs as R
    blocks = radio()
    return R.c_header_text(R.c_header({n: blocks.pop("SOC_OTR_" + n) for n in R.RADIO_C_CONSTS}, blocks))


def regs_map_h():
    from .iface import regs_map_h
    return regs_map_h()


def rfcat_limits_h():
    out = ["/* SPDX-License-Identifier: MIT */", "/* Generated from firmware/src/rfcat.toml, which says what each number is. */",
           "#ifndef SDRSOC_RFCAT_LIMITS_H", "#define SDRSOC_RFCAT_LIMITS_H", *("#define %-24s %du" % nv for nv in rfcat().items())]
    return "\n".join(out + ["#endif", ""])


HEADERS = {"sdrsoc/regs_map.h": regs_map_h, "sdrsoc/rfcat_limits.h": rfcat_limits_h, "otrcp_regs.h": otrcp_regs_h}    # by their place on the include path


def write(path):
    """whole or not at all: another process may be reading it"""
    path = Path(path); text = next(h for p, h in HEADERS.items() if Path(p).name == path.name)()
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix="." + path.name)
    with os.fdopen(fd, "w") as f: f.write(text)
    os.chmod(tmp, 0o644); os.replace(tmp, path)


if __name__ == "__main__":
    try:
        for p in sys.argv[1:]: write(p)
    except ModuleNotFoundError as e: sys.exit(f"sdrsoc.fwheaders: {e}")
