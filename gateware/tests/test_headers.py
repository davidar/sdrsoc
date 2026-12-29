# SPDX-License-Identifier: MIT
"""The firmware's C headers against the register description (iface.rdl), and the numbers of sim/fwradio.py against the firmware."""
import re

from sdrsoc import aes, cheader as H, iface as I, otrcp_regs as R, soc as S
from sdrsoc.sim import fwradio as F, programs

REGS_H, EXTRAS_H, PAGE_9_H = H.FIRMWARE / "include/sdrsoc/regs.h", programs.HERE / "soc.h", H.FIRMWARE / "otrcp/include/otrcp_regs.h"


def irq_bits(text): return {n: int(k) for n, k in re.findall(r"^#define\s+(SOC_\w*IRQ_\w+)\s+\(1u << (\d+)\)", text, re.M)}


def test_register_map(tmp_path):
    """regs.h, and the few registers that only the programs here use (soc.h), are what iface.regs_map_h makes: every register, and
    none besides"""
    fw, extras = H.defines(REGS_H), H.defines(EXTRAS_H)
    assert not fw.keys() & extras.keys()
    d = fw | extras
    (tmp_path / "h").write_text(I.regs_map_h()); made = H.defines(tmp_path / "h"); assert made.pop("SOC_IFACE_VERSION") == I.VERSION
    assert len(made) == len(S.MAP) and {n: d.get(n) for n in made} == made
    values = {"SOC_RXC_BUF_LEN": S.RXC_BUF_LEN, "SOC_RNG_DEC_DEFAULT": S.TRNG_DEC_RESET, "SOC_SYS_ID_VALUE": S.SOC_ID,
              "SOC_X_NET_ID_VALUE": I.REG["X_NET_ID"].reset}
    prefix = ("SOC_IRQ_", "SOC_SYS_", "SOC_TMR_", "SOC_MBX_", "SOC_CMD", "SOC_RXC_", "SOC_TXR_", "SOC_RNG", "SOC_X_SYS_", "SOC_X_MBX_", "SOC_X_NET_")
    assert {n for n in d if n.startswith(prefix)} - made.keys() == values.keys()
    assert {n: d[n] for n in values} == values


def test_interrupt_bits():
    bits, made = irq_bits(REGS_H.read_text()), irq_bits(I.regs_map_h())
    assert len(bits) == 7 and bits == {n: made[n] for n in bits} == {n: getattr(S, n[4:]) for n in bits}


def test_bits_in_regs_h():
    """the single bits that regs.h names, against the description's fields"""
    named = {n: 1 << int(k) for n, k in re.findall(r"^#define\s+(SOC_\w+)\s+\(1u << (\d+)\)", REGS_H.read_text(), re.M) if "IRQ_" not in n}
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


def test_page_9():
    """otrcp_regs.h, byte for byte: what otrcp_regs.py makes, with the radio's numbers as the header itself has them"""
    P, h = F.FIRMWARE_RADIO, H.defines(PAGE_9_H)
    radio = {n: h["SOC_OTR_" + n] for n in R.RADIO_C_CONSTS}
    assert (radio["CLK_DIV"], radio["N_SLOTS"], radio["SRC_SPINEL"]) == (P.clocks_per_us, P.zigbee_slots, P.src_rcp_mailbox)
    blocks = {n: v for n, v in h.items() if n.startswith(("SOC_ZT_", "SOC_ZTX_", "SOC_GPSCAR_"))}                # those of the radio's own blocks
    assert R.c_header_text(R.c_header(radio, blocks)) == PAGE_9_H.read_text()


def test_opcodes_in_the_firmwares_sources():
    c = H.defines(H.FIRMWARE / "otrcp/src/radio.c")
    names = "CFG EN PUSH GO PUSH3 SRC_SHORT SRC_EXT SRC_CLEAR TX_RESET".split()
    assert {n: c["CMD_" + n] for n in names} == {n: getattr(F, "OP_" + n) for n in names}
    assert not (c["TXR_CLEAR"] | c["TXR_CHAIN"]) & dict(F.FIRMWARE_RADIO.cpu_forbidden_bits)[F.OP_TX_RESET]    # it never asks for the bit
