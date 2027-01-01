# SPDX-License-Identifier: MIT
"""The firmware's C headers, written and generated, against the register description (iface.rdl), and the numbers of sim/fwradio.py against the
firmware."""
import re, shutil, subprocess

import pytest

from sdrsoc import aes, cheader as H, fwheaders as W, iface as I, otrcp_regs as R, soc as S
from sdrsoc.sim import fwradio as F, programs

REGS_H, EXTRAS_H = H.FIRMWARE / "include/sdrsoc/regs.h", programs.HERE / "soc.h"


def test_register_map():
    """regs_map.h has every register but page 9's. regs.h, or soc.h for those that only the programs here use, says what each does, and
    defines none itself"""
    made = H.numbers(I.regs_map_h()); assert made.pop("SOC_IFACE_VERSION") == I.VERSION
    text = REGS_H.read_text() + EXTRAS_H.read_text(); d = H.numbers(text)
    assert len(made) == len(S.MAP) and not made.keys() & set(re.findall(r"^#define\s+(\w+)", text, re.M))
    assert [n for n in made if not re.search(r"^(/\*|  ) %s\b" % n, text, re.M)] == []
    values = {"SOC_RXC_BUF_LEN": S.RXC_BUF_LEN, "SOC_RNG_DEC_DEFAULT": S.TRNG_DEC_RESET, "SOC_SYS_ID_VALUE": S.SOC_ID,
              "SOC_X_NET_ID_VALUE": I.REG["X_NET_ID"].reset}
    prefix = ("SOC_IRQ_", "SOC_SYS_", "SOC_TMR_", "SOC_MBX_", "SOC_CMD", "SOC_RXC_", "SOC_TXR_", "SOC_RNG", "SOC_X_SYS_", "SOC_X_MBX_", "SOC_X_NET_")
    assert {n for n in d if n.startswith(prefix)} == values.keys()
    assert {n: d[n] for n in values} == values


@pytest.mark.skipif(not shutil.which("gcc"), reason="gcc not found")
def test_the_headers_compile_together(tmp_path):
    programs.headers()
    (tmp_path / "t.c").write_text("".join('#include "%s"\n' % h for h in ("soc.h", "sdrsoc/corestat.h", "sdrsoc/rfcat.h", "otrcp_regs.h")))
    subprocess.run(["gcc", "-Wall", "-Werror", "-fsyntax-only", *("-I%s" % d for d in programs.INC), tmp_path / "t.c"], check=True)


def test_bits_in_regs_h():
    """the single bits that regs.h names, against the description's fields"""
    named = {n: 1 << int(k) for n, k in re.findall(r"^#define\s+(SOC_\w+)\s+\(1u << (\d+)\)", REGS_H.read_text(), re.M)}
    prefix = {"SOC_X_SYS_ST_": "X_SYS_STATUS", "SOC_X_SYS_WDT_": "X_SYS_WDT_FEED", "SOC_AES_CTRL_": "AES_CTRL", "SOC_AES_ST_": "AES_STATUS",
              "SOC_CCM_CTRL_": "CCM_CTRL", "SOC_CCM_ST_": "CCM_STATUS"}
    made = {p + f.name.upper(): f.bits for p, r in prefix.items() for f in I.REG[r].fields.values()}
    assert len(named) == 15 and named == {n: made.get(n) for n in named}


def test_aes_page():
    """the two blocks that can sit on this page have their own numbers"""
    from amaranth_ble import ccm
    word = lambda n: (I.offset(n) & 0xFFF) >> 2
    assert [word("AES_" + n) for n in ("KEY0", "BLOCK0", "CTRL", "STATUS", "ID", "RESULT0")] == [aes.KEY0, aes.BLOCK0, aes.CTRL, aes.STATUS, aes.ID, aes.RESULT0]
    assert I.REG["AES_ID"].reset == aes.AES_ID == ccm.AES_ID and I.REG["CCM_CAPS"].reset == ccm.CCM_ID
    assert (word("CCM_BUF"), I.REG["CCM_BUF"].n, I.REG["CCM_HMASK"].reset) == (ccm.BUF0, ccm.BUF_WORDS, ccm.HMASK_RESET)


def test_radio_numbers():
    """radio.toml has what the header of page 9 needs from the radio, and nothing in it takes a register's name"""
    d = H.numbers(W.otrcp_regs_h())
    assert d.items() >= W.radio().items() and {n: d["SOC_" + n] for n in R.MAP} == R.MAP


def test_rfcat_limits():
    """a floor for each of the four rates that rfcat_bits.c asks for, small enough for its table of bytes"""
    d = H.numbers(W.rfcat_limits_h())
    rx = {"RFC_RX_OP", "RFC_RX_CAPTURE", "RFC_RX_SAMPLE_HZ", "RFC_RX_GAIN", "RFC_RX_RSSI_OFFSET_DB", "RFC_RX_CS_DB", *("RFC_RX_RSSI_ADJ_DB_%d" % r for r in range(4)), *("RFC_RX_%s_%d" % (n, r) for n in ("RATIO", "MID") for r in range(4))}
    assert d == W.rfcat() and d.keys() == {"RFC_CW_RUN_US", *("RFC_CW_DEV_MIN_%d" % r for r in range(4))} | rx
    assert d.pop("RFC_CW_RUN_US") and d.pop("RFC_RX_SAMPLE_HZ") and max(d.values()) < 256


def test_opcodes_in_the_firmwares_sources():
    c = H.defines(H.FIRMWARE / "otrcp/src/radio.c")
    names = "CFG EN PUSH GO PUSH3 SRC_SHORT SRC_EXT SRC_CLEAR TX_RESET".split()
    assert {n: c["CMD_" + n] for n in names} == {n: getattr(F, "OP_" + n) for n in names}
    assert not (c["TXR_CLEAR"] | c["TXR_CHAIN"]) & dict(F.FIRMWARE_RADIO.cpu_forbidden_bits)[F.OP_TX_RESET]    # it never asks for the bit
