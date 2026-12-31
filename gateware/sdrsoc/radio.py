# SPDX-License-Identifier: MIT
"""RadioPort: everything Soc must be told about the radio it sits in. Data only (standard library), so host tools may import it.

The radio is any block with timed transmit and tagged receive: it takes 32-bit command words ([31:24] opcode) from the host
and the CPU over one merged bus, and hands out 32-bit packet words ([31:26] source id, [25:24] kind). What the
SoC's own words mean is in the SoC's files (soc.py, otrcp_regs.py); their numbers belong to the radio and come in here. Soc(radio=RadioPort(...)) is the
only way in: nothing in this package holds a default radio. example_radio.py is a neutral example.

The snoop of a transceiver's gain register, slot renumbering on the merged bus and the priority of the SoC's packet words among
the radio's own stay outside: they are the radio's side of the port.
"""
from dataclasses import dataclass, fields


CAPTURE_KINDS = ("frame",)         # "frame": one frame at a time into a buffer the CPU reads, then armed again
CAPTURES_MAX = 8                   # IO pages 10-13 hold them, two a page
CAPTURE_BUF_MAX = 508              # bytes: the count has 9 bits and the buffer is whole words


@dataclass(frozen=True, kw_only=True)
class CapturePort:
    """One more receive capture, for receivers that are not BLE positions: the radio lists what it has, Soc builds a capture for each
    (Soc.captures[name] holds its inputs) and the firmware finds them by index, 1 up, in the order given (X_SYS_CAPTURES counts them)."""
    name: str                        # of the ports: cap_<name>_sof ...
    positions: int                   # receivers it chooses among (1-32)
    buf_len: int = 264               # bytes of a frame it holds
    kind: str = "frame"

    def __post_init__(self):
        def need(ok, what):
            if not ok: raise ValueError("CapturePort: " + what)
        need(self.name.isidentifier() and self.name == self.name.lower(), "name: a lower-case identifier")
        need(1 <= self.positions <= 32, "1-32 positions")
        need(4 <= self.buf_len <= CAPTURE_BUF_MAX and self.buf_len % 4 == 0, "buf_len: whole words, %d bytes at most" % CAPTURE_BUF_MAX)
        need(self.kind in CAPTURE_KINDS, "kind: one of %s" % (CAPTURE_KINDS,))


@dataclass(frozen=True, kw_only=True)
class RadioPort:
    # ---- time
    stamp_rate: int                  # samples per second: Soc.now counts them, Soc.now_stb strobes once per sample
    clocks_per_us: int               # of Soc's own clock (the free-running radio clock of IO page 9)
    # ---- receivers
    ble_positions: int               # rx_sof / rx_stb / ... (0-32: SOC_RXC_CTRL's slot field has 5 bits)
    zigbee_slots: int                # 802.15.4: z_sof / ... with Soc(otrcp=True) (1-12: three energy words of four)
    captures: tuple = ()             # CapturePorts: more captures than the BLE one, for any other receivers (none: nothing is built)
    # ---- opcodes of the host's words to the SoC itself
    op_mailbox: int                  # a byte for the CPU's mailbox
    op_control: int                  # run / hold, status report
    op_load: int                     # RAM load, debug staging
    op_debug: int                    # debug bus access
    op_rcp_mailbox: int              # a byte for the second (Spinel) mailbox
    op_rcp_control: int              # LO-away bit, release of the transmit buffer
    # ---- opcodes of the radio's words the SoC has to know (all others pass unseen)
    exclusive_ops: tuple             # after one of these the bus stays free for 3 clocks (the radio takes 3 bytes from it)
    buffer_ops: tuple                # words that write or send the shared 802.15.4 transmit buffer: only its owner's pass
    go_ops: tuple                    # those of buffer_ops that send it (a refused one from the host is reported)
    guard_config_op: int             # host words dropped while the CPU runs the 802.15.4 MAC: this configuration opcode ...
    guard_config_fields: tuple       # ... with its field number [21:16] in one of these (first, last) ranges,
    guard_ops: tuple                 # these opcodes,
    guard_op_ranges: tuple           # and these (first, last) opcode ranges
    # ---- packet word source ids
    src_mailbox: int                 # out: mailbox bytes and reports
    src_rcp_mailbox: int             # out: Spinel mailbox bytes
    src_ble_result: int              # in: timed BLE transmit results (kind 3 time, kind 2 result)
    src_mac_events: tuple            # in: words the 802.15.4 event FIFO copies
    # ---- SAFETY: ((opcode, bits), ...): bits CmdMerge clears in every CPU word with that opcode. What only the host may do to
    # the radio (such as lifting a transmit limit) is listed here, so no firmware can do it. There is no default: a port built
    # without it raises. A radio with nothing to protect says so with an empty tuple.
    cpu_forbidden_bits: tuple = None

    def __post_init__(self):
        if self.cpu_forbidden_bits is None:
            raise ValueError("RadioPort: cpu_forbidden_bits not given. It lists the command bits no CPU word may carry (a safety "
                             "property of the radio); write () only if the CPU may send this radio anything the host may")
        def need(ok, what):
            if not ok: raise ValueError("RadioPort: " + what)
        for f in fields(self):                     # a list would make a frozen port mutable
            if f.type is tuple: need(isinstance(getattr(self, f.name), tuple), f.name + " must be a tuple")
        need(self.stamp_rate > 0 and self.stamp_rate % 1_000_000 == 0, "stamp_rate must be whole samples per microsecond")
        need(1 < self.stamps_per_us <= 64, "2-64 stamps per microsecond (SOC_TMR_SUB has 6 bits)")
        need(self.clocks_per_us > 1, "clocks_per_us must be at least 2")
        need(0 <= self.ble_positions <= 32, "0-32 BLE positions")
        need(1 <= self.zigbee_slots <= 12, "1-12 802.15.4 slots")
        need(all(isinstance(c, CapturePort) for c in self.captures), "captures: CapturePorts")
        need(len(self.captures) <= CAPTURES_MAX, "%d captures at most" % CAPTURES_MAX)
        need(len({c.name for c in self.captures}) == len(self.captures), "two captures have one name")
        own = self.host_ops
        radio = (*self.exclusive_ops, *self.buffer_ops, *self.guard_ops, self.guard_config_op, *(o for r in self.guard_op_ranges for o in r))
        need(all(0 <= o <= 0xFF for o in own + radio), "opcodes have 8 bits")
        need(len(set(own)) == len(own), "two of the SoC's own opcodes are equal")
        need(not set(own) & set(radio), "an opcode is both the SoC's own and the radio's")
        need(set(self.go_ops) <= set(self.buffer_ops), "go_ops must be among buffer_ops")
        need(self.buffer_ops and self.go_ops and self.src_mac_events, "buffer_ops, go_ops and src_mac_events must not be empty")
        need(all(0 <= a <= b <= 63 for a, b in self.guard_config_fields), "guard_config_fields: ranges of a 6-bit field")
        need(all(a <= b for a, b in self.guard_op_ranges), "guard_op_ranges: (first, last)")
        src = (self.src_mailbox, self.src_rcp_mailbox, self.src_ble_result, *self.src_mac_events)
        need(all(0 <= s <= 63 for s in src) and len(set(src)) == len(src), "source ids: distinct 6-bit numbers")
        ops = [o for o, _b in self.cpu_forbidden_bits]
        need(len(set(ops)) == len(ops) and all(0 <= o <= 0xFF for o in ops), "cpu_forbidden_bits: one entry per 8-bit opcode")
        need(all(0 < b < 1 << 24 for _o, b in self.cpu_forbidden_bits), "cpu_forbidden_bits: a mask within [23:0], not 0")

    @property
    def stamps_per_us(self): return self.stamp_rate // 1_000_000

    @property
    def host_ops(self):
        return self.op_mailbox, self.op_control, self.op_load, self.op_debug, self.op_rcp_mailbox, self.op_rcp_control
