# SPDX-License-Identifier: MIT
"""The radio that ../../../firmware is written for, as a RadioPort: for the simulations that run it, whose stand-ins for the radio
speak these numbers too. This is the only place under gateware/ that has them.

What the firmware has in regs.h and in otrcp/radio.toml is read from there. The rest is written out here: the opcodes that the firmware has in C sources
(tests/test_headers.py compares them), and those that only the host sends.

A design builds its Soc from its own port. If it runs this firmware, the two have to be equal: test that.
"""
from ..cheader import FIRMWARE, defines
from ..fwheaders import radio
from ..radio import RadioPort

HEADER = defines(FIRMWARE / "include/sdrsoc/regs.h") | radio()
_o = lambda name: HEADER["SOC_OTR_" + name]
SOF_LATENCY_CHAN, SOF_LATENCY_ZFOLD, FLAGS2_ZFOLD = _o("SOF_LATENCY_CHAN"), _o("SOF_LATENCY_ZFOLD"), _o("FLAGS2_ZFOLD")
OP_BLE_PUSH3, OP_BLE_PUSH1, OP_BLE_SET, OP_BLE_AT, OP_BLE_CTL = (HEADER["SOC_OP_BLE_" + n] for n in ("PUSH3", "PUSH1", "SET", "AT", "CTL"))
BLE_SLOT0 = HEADER["SOC_SRC_BLE0"]   # in OP_BLE_SET: the slot number of BLE position 0
# the 802.15.4 side, as otrcp/src/radio.c has it: configuration and receiver enable; the transmit buffer (one byte, three bytes, send, send
# as raw GFSK); the source-match table; transmitter reset
OP_CFG, OP_EN, OP_PUSH, OP_GO, OP_GO_RAW, OP_PUSH3, OP_SRC_SHORT, OP_SRC_EXT, OP_SRC_CLEAR, OP_TX_RESET = 0x10, 0x11, *range(0x20, 0x28)
SRC_MAC = 60                         # transmit results
CAP_BASE = 1 << 10                   # a capability word (Soc.capabilities) with no bit in it that the firmware looks at


def word(op, data=0): return op << 24 | data


FIRMWARE_RADIO = RadioPort(
    stamp_rate=60_000_000, clocks_per_us=_o("CLK_DIV"), ble_positions=HEADER["SOC_BLE_RF_SLOTS"], zigbee_slots=_o("N_SLOTS"),
    op_mailbox=0x1C, op_control=0x1D, op_load=0x1E, op_debug=0x1F, op_rcp_mailbox=0x56, op_rcp_control=0x57,
    exclusive_ops=(OP_BLE_PUSH3, OP_PUSH3), buffer_ops=(OP_PUSH, OP_PUSH3, OP_GO, OP_GO_RAW), go_ops=(OP_GO, OP_GO_RAW),
    guard_config_op=OP_CFG, guard_config_fields=((0, 12), (24, 31)), guard_ops=(OP_SRC_SHORT, OP_SRC_EXT, OP_SRC_CLEAR),
    guard_op_ranges=((HEADER["SOC_ZT_CMD_ZT_PUSH3"], HEADER["SOC_ZT_CMD_KEY"]),),
    src_mailbox=54, src_rcp_mailbox=_o("SRC_SPINEL"), src_ble_result=55, src_mac_events=(SRC_MAC, HEADER["SOC_ZT_SRC_THREAD"]),
    cpu_forbidden_bits=((OP_TX_RESET, 1 << 2),),   # [2] lifts the duty limit: the host's alone
)
