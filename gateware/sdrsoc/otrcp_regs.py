# SPDX-License-Identifier: MIT
"""IO page 9 of the SoC (Soc(otrcp=True)): what OpenThread's radio co-processor needs from the gateware when it runs on the soft
core. No Amaranth here, so that the gateware, the benches, host tools and the firmware's C header share one table. The numbers
that belong to the radio (opcodes, source ids, slot count, clock ratio) are not here: they are in the RadioPort (radio.py), which
the word helpers below take as their first argument. A design may forward this table with its own port applied, so that its host
tools need not name the port. Addresses and bits come from the register description, iface.rdl.

Offsets are from IO_BASE (0x8000_0000), as soc.MAP's. The parts:

  receive capture   every frame of one 802.15.4 slot, whole, into a ring of 16 buffers with a descriptor each. A frame is taken if
                    its SOF comes while the capture is on and a buffer is free. Changing the slot or switching off abandons the frame
                    in progress; that one, and one that finds no buffer, is counted as dropped. A frame with a bad FCS is discarded
                    unless RXC_KEEP_BAD. The descriptor completes DESC_DELAY clocks after the EOF, when the radio has decided about
                    the automatic ACK and its frame-pending bit. X_OTR_RX_POP releases the oldest.
  event FIFO        copies of the radio's packet words from radio.src_mac_events (transmit results, Thread events), while
                    CTRL_EVENTS is set
  radio clock       microseconds, 64 bits. It runs while the core is held and while the samples stop. Reading CLK_LO latches the rest.
  energy            of every slot, live and the highest since X_OTR_ED_CLR
  transmit owner    the radio has one 802.15.4 transmit buffer for the host and the core. OWN_CLAIM takes it if it is idle; from then on
                    the host's radio.buffer_ops words are dropped, and the core's are dropped while it does not own it. The ownership
                    lapses after 2^OWN_IDLE_LIMIT_LOG2 clocks without use, or when the host releases it (OTC_RELEASE).
  host-word guard   while CTRL_RCP_ACTIVE is set, host words that would change the 802.15.4 MAC under the core are dropped (guarded())
  LO bit            the radio is away on another frequency: said by the host (OTC_AWAY) or by the radio (Soc.lo_away_hw)
  second mailbox    bytes and end marks both ways, for Spinel, beside the HCI mailbox
"""

from . import iface

_bits, _shift = iface.bits, iface.shift

CONTRACT_VERSION = iface.REG["X_OTR_CAPS"].fields["version"].reset
OTR_PAGE = iface.page("otr")
OTR_ID_VALUE = iface.REG["X_OTR_ID"].reset     # a historical value; the firmware checks it

MAP = iface.offsets("otr")                     # {"X_OTR_ID": 0x9000, ...}
RX_BUF_WORDS = iface.REG["X_OTR_RX_BUF"].n     # the head frame's PSDU

# X_OTR_CAPS bits
CAP_RX, CAP_EV, CAP_ED, CAP_OWN, CAP_LO, CAP_SMBX, CAP_GUARD, CAP_ZTHREAD = (
    _bits("X_OTR_CAPS", n) for n in ("rx", "ev", "ed", "own", "lo", "smbx", "guard", "zthread"))
CAPS_SLOTS_SHIFT, CAPS_RING_SHIFT, CAPS_VERSION_SHIFT = (_shift("X_OTR_CAPS", n) for n in ("slots", "ring", "version"))

# X_OTR_CTRL bits
CTRL_RCP_ACTIVE = _bits("X_OTR_CTRL", "rcp_active")      # host-word guard on
CTRL_EVENTS = _bits("X_OTR_CTRL", "events")              # the event FIFO copies words

# X_OTR_RX_CTRL
RXC_ENABLE = _bits("X_OTR_RX_CTRL", "enable")
RXC_SLOT_SHIFT = _shift("X_OTR_RX_CTRL", "slot")
RXC_KEEP_BAD = _bits("X_OTR_RX_CTRL", "keep_bad")

# X_OTR_RX_STAT
RXS_READY = _bits("X_OTR_RX_STAT", "ready")
RXS_WAITING_SHIFT = _shift("X_OTR_RX_STAT", "waiting")
# X_OTR_RX_DESC fields
DESC_LEN_MASK = _bits("X_OTR_RX_DESC", "len")            # bytes received incl. FCS
DESC_FCS_OK = _bits("X_OTR_RX_DESC", "fcs_ok")
DESC_RSSI_SHIFT = _shift("X_OTR_RX_DESC", "rssi")
DESC_AR = _bits("X_OTR_RX_DESC", "ar")
DESC_ACKED = _bits("X_OTR_RX_DESC", "acked")             # an automatic ACK was scheduled for the frame
DESC_ACK_FP = _bits("X_OTR_RX_DESC", "ack_fp")
DESC_OWN_TX = _bits("X_OTR_RX_DESC", "own_tx")           # our transmitter was active between SOF and EOF
DESC_SLOT_SHIFT = _shift("X_OTR_RX_DESC", "slot")
DESC_SUB_SHIFT = _shift("X_OTR_RX_DESC", "sub")          # SOC_TMR_SUB at SOF
RING_FRAMES = iface.REG["X_OTR_CAPS"].fields["ring"].reset
FRAME_BYTES = 4 * RX_BUF_WORDS
DESC_DELAY = 16                                # clocks after EOF the descriptor completes (FP decided)

# event FIFO
EV_DEPTH = 32
EVS_NONEMPTY = _bits("X_OTR_EV_STAT", "nonempty")
EVS_LEVEL_SHIFT = _shift("X_OTR_EV_STAT", "waiting")

# free-running radio clock (the SoC's clock / RadioPort.clocks_per_us; never stops, never reset by `run`)
CLKN_RUNNING = _bits("X_OTR_CLK_NOW", "running")         # a sample strobe came in the last 2^16 clocks
CLK_RUNNING_LOG2 = 16

# TX owner
OWN_CLAIM = _bits("X_OTR_TX_OWN", "claim")
OWN_OWNED, OWN_REFUSED, OWN_BUSY = (_bits("X_OTR_TX_OWN", n) for n in ("owned", "refused", "busy"))
OWN_LAPSES_SHIFT = _shift("X_OTR_TX_OWN", "lapses")
OWN_IDLE_LIMIT_LOG2 = 20                       # 2^20 clocks at 120 MHz = 8.7 ms idle -> lapse
OWN_HISTORY = 8                                # clocks: a host buffer word this recent refuses a claim

# LO bit
LO_AWAY, LO_MOVED, LO_HOST, LO_HW = (_bits("X_OTR_LO", n) for n in ("away", "moved", "by_host", "by_radio"))

# X_OTR_RXGAIN: what Soc.gain_index carries. 0 = unknown.
RXGAIN_MASK = _bits("X_OTR_RXGAIN", "index")
RXGAIN_VALID = _bits("X_OTR_RXGAIN", "valid")

# X_OTR_FLAGS2: the radio's capability word, Soc.capabilities as given. The firmware
# picks the 802.15.4 SOF latency by one bit of it (c_header: FLAGS2_ZFOLD, SOF_LATENCY_*, the radio's numbers).

# Spinel mailbox
SMBX_RX_DEPTH, SMBX_TX_DEPTH = 1024, 512
SMBX_VALID, SMBX_EOP = _bits("X_SMBX_RX", "valid"), _bits("X_SMBX_RX", "eop")
SMBX_EOP_EVERY = 1280                          # firmware: an EOP at least this often (NET datagrams <= 1452 bytes)

# IRQ bits (SOC_IRQ_* widen to 32 bits with otrcp=True)
X_IRQ_OTR_RX, X_IRQ_OTR_EV, X_IRQ_SMBX_RX, X_IRQ_SMBX_TX, X_IRQ_OTR_LO, X_IRQ_OTR_LAPSE = (
    iface.IRQ["X_IRQ_" + n] for n in ("OTR_RX", "OTR_EV", "SMBX_RX", "SMBX_TX", "OTR_LO", "OTR_LAPSE"))
LATCHED_OTR = (1 << X_IRQ_OTR_LO) | (1 << X_IRQ_OTR_LAPSE)

# ---- host side ------------------------------------------------------------------------------------------------------
OTC_AWAY, OTC_SET_AWAY, OTC_RELEASE = 1 << 0, 1 << 8, 1 << 9
# A firmware .bin that carries OpenThread's ot-rcp: otGetVersionString()'s "OPENTHREAD/<rev>; <platform>; <date>" sits
# in .rodata (nimble-otrcp.bin: "OPENTHREAD/<rev>; rv32-softcore; ..."; the NimBLE-only
# sdrsoc-ll.bin has no such bytes). Such a firmware sets the host-word guard when it starts, so
# an RCP on the host cannot work beside it: host tools look for these bytes before they load a firmware.
OT_RCP_SIGNATURE = b"OPENTHREAD/"


def firmware_has_ot_rcp(data):
    """True when the firmware image bytes carry ot-rcp (OT_RCP_SIGNATURE)."""
    return OT_RCP_SIGNATURE in bytes(data)


def guarded(radio, word):
    """True if a HOST word is dropped by the guard (X_OTR_CTRL [0] set). The reference for the gateware's test."""
    op = (word >> 24) & 0xFF
    if op == radio.guard_config_op:
        return any(a <= (word >> 16) & 0x3F <= b for a, b in radio.guard_config_fields)
    return op in radio.guard_ops or any(a <= op <= b for a, b in radio.guard_op_ranges)


# ---- word builders and decoders (host tools, benches) ---------------------------------------------------------------
def rx2_words(radio, data, eop=True):
    """op_rcp_mailbox words for a Spinel datagram (EOP on the last byte)."""
    data = bytes(data)
    return [(radio.op_rcp_mailbox << 24) | b | (int(eop and k == len(data) - 1) << 8) for k, b in enumerate(data)]


def otr_ctl_word(radio, away=None, release=False):
    w = radio.op_rcp_control << 24
    if away is not None:
        w |= OTC_SET_AWAY | (OTC_AWAY if away else 0)
    return w | (OTC_RELEASE if release else 0)


def spinel_datagrams(radio, words):
    """src_rcp_mailbox words (as the host sees them) -> list of (bytes, ok): ok = the EOP count matched."""
    out, cur = [], bytearray()
    for w in words:
        if (w >> 26) != radio.src_rcp_mailbox:
            continue
        kind = (w >> 24) & 3
        if kind == 1:
            cur.append(w & 0xFF)
        elif kind == 2:
            out.append((bytes(cur), (w & 0xFFFF) == (len(cur) & 0xFFFF)))
            cur = bytearray()
    return out


def decode_desc(d):
    return dict(length=d & DESC_LEN_MASK, fcs_ok=bool(d & DESC_FCS_OK), rssi=(d >> DESC_RSSI_SHIFT) & 0xFF,
                ar=bool(d & DESC_AR), acked=bool(d & DESC_ACKED), ack_fp=bool(d & DESC_ACK_FP),
                own_tx=bool(d & DESC_OWN_TX), slot=(d >> DESC_SLOT_SHIFT) & 0xF, sub=(d >> DESC_SUB_SHIFT) & 0x3F)


def caps_value(n_slots, zthread=False):
    return (CAP_RX | CAP_EV | CAP_ED | CAP_OWN | CAP_LO | CAP_SMBX | CAP_GUARD | (CAP_ZTHREAD if zthread else 0)
            | (n_slots << CAPS_SLOTS_SHIFT) | (RING_FRAMES << CAPS_RING_SHIFT)
            | (CONTRACT_VERSION << CAPS_VERSION_SHIFT))


C_CONSTS = ("CTRL_RCP_ACTIVE", "CTRL_EVENTS", "RXC_ENABLE", "RXC_SLOT_SHIFT", "RXC_KEEP_BAD", "RXS_READY",
            "RXS_WAITING_SHIFT", "DESC_LEN_MASK", "DESC_FCS_OK", "DESC_RSSI_SHIFT", "DESC_AR", "DESC_ACKED",
            "DESC_ACK_FP", "DESC_OWN_TX", "DESC_SLOT_SHIFT", "DESC_SUB_SHIFT", "RING_FRAMES", "EVS_NONEMPTY",
            "EVS_LEVEL_SHIFT", "CLK_DIV", "CLKN_RUNNING", "N_SLOTS", "OWN_CLAIM", "OWN_OWNED", "OWN_REFUSED",
            "OWN_BUSY", "OWN_LAPSES_SHIFT", "LO_AWAY", "LO_MOVED", "LO_HOST", "LO_HW", "SMBX_VALID", "SMBX_EOP",
            "SMBX_EOP_EVERY", "SRC_SPINEL", "ST_TXBUF_OWNED", "CAP_RX", "CAP_EV", "CAP_ED", "CAP_OWN", "CAP_LO",
            "CAP_SMBX", "CAP_GUARD", "CAP_ZTHREAD", "RXGAIN_MASK", "RXGAIN_VALID", "FLAGS2_ZFOLD",
            "SOF_LATENCY_CHAN", "SOF_LATENCY_ZFOLD")


# those of C_CONSTS that are the radio's: c_header's argument
RADIO_C_CONSTS = ("CLK_DIV", "N_SLOTS", "SRC_SPINEL", "ST_TXBUF_OWNED", "FLAGS2_ZFOLD", "SOF_LATENCY_CHAN", "SOF_LATENCY_ZFOLD")


def c_header(radio_consts, extra=None):
    """{name: value} for the firmware's header: this table, the radio's RADIO_C_CONSTS (a dict), then `extra` as it is."""
    assert set(radio_consts) == set(RADIO_C_CONSTS), set(radio_consts) ^ set(RADIO_C_CONSTS)
    d = {"SOC_OTR_ID_VALUE": OTR_ID_VALUE, "SOC_OTR_CONTRACT_VERSION": CONTRACT_VERSION}
    for n, a in MAP.items():
        d["SOC_" + n] = a
    for n in ("X_IRQ_OTR_RX", "X_IRQ_OTR_EV", "X_IRQ_SMBX_RX", "X_IRQ_SMBX_TX", "X_IRQ_OTR_LO", "X_IRQ_OTR_LAPSE"):
        d["SOC_" + n] = globals()[n]
    for n in C_CONSTS:
        d["SOC_OTR_" + n] = radio_consts[n] if n in radio_consts else globals()[n]
    d.update(extra or {})
    return d


def c_header_text(header):
    """header: what c_header returned. fwheaders.py makes the firmware's, when that is built."""
    lines = ["/* SPDX-License-Identifier: MIT */",
             "/* IO page 9, the 802.15.4 read paths and the Spinel mailbox. Generated when the firmware is built: the registers from",
             "   gateware/sdrsoc/iface.rdl, the radio's numbers from firmware/otrcp/radio.toml. Offsets from SOC_MMIO_BASE, as regs.h. */",
             "#ifndef SDRSOC_OTRCP_REGS_H", "#define SDRSOC_OTRCP_REGS_H"]
    lines += ["#define %-28s 0x%08Xu" % (n, v) for n, v in header.items()]
    return "\n".join(lines + ["#endif", ""])


def write_c_header(path, header):
    with open(path, "w") as f: f.write(c_header_text(header))
