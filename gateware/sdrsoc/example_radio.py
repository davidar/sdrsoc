# SPDX-License-Identifier: MIT
"""A made-up radio: shows what a RadioPort holds, and lets tests check that Soc takes its numbers from the port. No design uses these
numbers and no firmware is written for them."""
from .radio import RadioPort

EXAMPLE_RADIO = RadioPort(
    stamp_rate=16_000_000, clocks_per_us=64,          # 16 MS/s in a 64 MHz clock
    ble_positions=3, zigbee_slots=2,
    op_mailbox=0x01, op_control=0x02, op_load=0x03, op_debug=0x04, op_rcp_mailbox=0x05, op_rcp_control=0x06,
    exclusive_ops=(0x82,), buffer_ops=(0x81, 0x82, 0x83), go_ops=(0x83,),
    guard_config_op=0x90, guard_config_fields=((0, 7),), guard_ops=(0x91,), guard_op_ranges=((0xA0, 0xA3),),
    src_mailbox=1, src_rcp_mailbox=2, src_ble_result=3, src_mac_events=(4,),
    cpu_forbidden_bits=((0x8F, 0x000001),),           # 0x8F: this radio's reset word, whose bit 0 lifts its transmit limit
)
