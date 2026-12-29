# SPDX-License-Identifier: MIT
"""NimBLE's controller (`make -C firmware rv32`) on the Soc (soc_vsim.py with a reply): HCI Reset, a
static random address, scannable advertising at 20 ms; a SCAN_REQ to our address arrives in the receive window
after the first ADV_IND; prints the HCI events, the command words the firmware sends, and the time from the
SCAN_REQ's EOF to the SCAN_RSP's BLE_AT on the radio's command bus, which has to come well within T_IFS (150 us).

    python -m sdrsoc.sim.nimble_ifs firmware/build/rv32/sdrsoc-ll.bin [cycles]
"""
import sys, time

from .fwradio import FIRMWARE_RADIO as P, HEADER, OP_BLE_AT, word
from .soc_vsim import run

ADDR = bytes([0x55, 0x44, 0x33, 0x22, 0x11, 0xC0])                     # static random C0:11:22:33:44:55, LE
HCI = [(400000, bytes.fromhex("01030c00")),                            # Reset
       (700000, bytes.fromhex("01052006") + ADDR),                     # LE Set Random Address
       (1000000, bytes.fromhex("0106200f" "2000" "2000" "00" "01" "00" "000000000000" "07" "00")),  # ADV_IND, 20 ms, random
       (1300000, bytes.fromhex("010a200101"))]                         # LE Set Advertising Enable
SCAN_REQ = bytes([0xC3, 12]) + bytes([1, 2, 3, 4, 5, 0xC6]) + ADDR      # ScanA random, AdvA = ours
# reply SOF this many clocks after the ADV_IND's "done": T_IFS + the receive path's SOF latency + the radio
# round trip, + 5 us into the window (2 clocks per stamp)
AFTER = 2 * (sum(HEADER["SOC_" + n] for n in ("T_IFS", "RX_SOF_LATENCY", "TX_LATENCY", "RADIO_EXTRA")) + 300)


def main(fw, cycles=6000000):
    cmds = [(20, word(P.op_control, 1))]
    for t, b in HCI:
        cmds += [(t + 2 * k, word(P.op_mailbox, x)) for k, x in enumerate(b)]
    t0 = time.time()
    words, merged, eofs, out = run(cmds, cycles=cycles, firmware=fw, reply=(SCAN_REQ, AFTER))
    print(f"{cycles} clocks in {time.time() - t0:.0f} s")
    print("HCI from the controller:", bytes(w & 0xFF for c, w in words if (w >> 24) & 3 == 1).hex())
    print("bench events:", [l for l in out.splitlines() if l[:1] in "TSE"])
    cpu = [(c, w) for c, w in merged if (w >> 24) not in (P.op_mailbox, P.op_control)]
    for c, w in cpu:
        print(f"  {c:9d} {w:08x}")
    ats = [c for c, w in cpu if w >> 24 == OP_BLE_AT]
    res = []
    for e in eofs:
        nxt = [c for c in ats if c > e]
        if nxt:
            res.append(nxt[0] - e)
            print(f"EOF at {e} -> next BLE_AT at {nxt[0]}: {nxt[0] - e} clocks = {(nxt[0] - e) / 120:.2f} us")
    return res


if __name__ == "__main__":
    main(sys.argv[1], int(sys.argv[2]) if len(sys.argv) > 2 else 6000000)
