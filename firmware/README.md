# Firmware for an SDR's soft RISC-V core

The firmware of a soft RISC-V core inside an FPGA software-defined radio: an XC7K325T SDR built on the B210 design
(AD9361 transceiver). The radio's gateware demodulates and modulates BLE LE 1M and IEEE 802.15.4 itself. The core runs
the Apache NimBLE **controller** (link layer only, HCI out) and, beside it, OpenThread's radio co-processor, and drives
the gateware through memory-mapped registers. The BLE and Thread host stacks run on a PC.

It began as a port inside a NimBLE tree; "the port" below means this firmware.

Licensing: the files here are MIT licensed, as each file's `SPDX-License-Identifier` line says. The three stacks under
`ext/` are submodules with their own licences: NimBLE Apache-2.0, OpenThread and lwIP BSD-3-Clause.

## Where things are

| path | what |
|---|---|
| `Makefile` | every build and test; its head lists the targets and options |
| `cfg/syscfg.yml`, `tools/nimble_syscfg.py` | our syscfg overrides, and the script that makes `syscfg.h` without `newt` |
| `include/sdrsoc/` | `regs.h` + `arch.h`, the SoC contract, and the headers of the modules below |
| `otrcp/radio.toml` | the numbers of the 802.15.4 radio |
| `src/rfcat.toml` | which GFSK frames the radio's own gate refuses, for the RfCat endpoint |
| `arch/rv32/`, `arch/native/` | reset, trap entry and linker script; the SoC simulated in a host process |
| `src/` | `main.c`, `soc_hal_timer.c` (`hal_timer` on the SoC's 1 MHz timer), `rxcal.c` (receive calibration), `lonotice*.c` (radio-away notice), `rfcat_*.c` (RfCat endpoint), `soc_wdt.c` (watchdog kick) |
| `ble/driver/` | the BLE PHY driver: `ble_phy.c` (the `controller/ble_phy.h` API on the gateware), `ble_hw.c` (AES, RNG, software filter list), `ccm_hw.c` (BLE AES-CCM on the SoC's AES block), `aes128.c` + `ble_ccm.c` (software fallback), `include/ble/xcvr.h` (scheduler constants), `syscfg.yml` (`SOC_AES_HW`) |
| `ble/transport/` | HCI transport over the SoC's byte mailbox in H4 framing (`BLE_TRANSPORT_HS: custom`), the vendor commands 0xFFF0-0xFFF4 and the host-silence timer (0xFFF5 is in `src/lonotice.c`, see "Radio-away notice") |
| `npl/bare/` | a single-thread, interrupt-driven NPL with no RTOS; its README says what it does and does not provide |
| `net/` | IPv6 router advertisements on the SoC's network page (`soc_net.c`, `ra_sched.c`), the lwIP variant (`net_lwip.c`, `soc_lwip.c`, `lwip/` its options), UDP for the RfCat endpoint (`soc_udp.c`) |
| `otrcp/` | OpenThread's platform layer on the gateware's 802.15.4 MAC |
| `test/`, `tools/` | unit tests, simulated-air tests, benches; an RV32IM instruction-set simulator |
| `ext/nimble` | NimBLE with three hooks (below) |
| `ext/openthread`, `ext/lwip` | OpenThread (main at e40106e) and lwIP 2.2.1, unmodified |

NimBLE itself gains three opt-in hooks in `nimble/controller`, off by default, on the branch `ext/nimble` points at:
`BLE_LL_EXT_SCHED_BLOCK` in the scheduler, which the radio-away notice uses; `BLE_PHY_ENC_TX_FIT` in the connection's
transmit path, which lets the driver hold back a new PDU that would come too late (see "Encryption"); and
`BLE_PHY_TX_STAGE`, which names the next data PDU so that the driver can prepare it ahead (`STAGE`, see "Long
packets and the reply at T_IFS"). The branch also fixes channel selection algorithm #1, which took the wrong channel for one connection event
in 37 under a reduced channel map. `NIMBLE=<tree>` builds against another NimBLE tree that has the hooks.

## The hardware contract

The registers are described once, in `../gateware/sdrsoc/iface.rdl`, for the gateware and for this firmware. The build
generates two headers from it into `$(OUT)/gen` (`../gateware/sdrsoc/fwheaders.py`): `sdrsoc/regs_map.h`, the offsets
and interrupt bits, and `otrcp_regs.h`, IO page 9 with the 802.15.4 radio's numbers from `otrcp/radio.toml`. A third,
`sdrsoc/rfcat_limits.h`, comes from `src/rfcat.toml`. That takes
Python 3.11 and `pip install systemrdl-compiler`; `make PYTHON=<python>` names an interpreter that has it, and `pyyaml`
for `syscfg.h`. `include/sdrsoc/regs.h`, written by hand, includes the first and says what the registers do. RAM is
256 KB at address 0 and holds code, data and stack; the host loads the image. MMIO is at `0x8000_0000`.

| block | offsets | what the firmware uses it for |
|---|---|---|
| interrupt controller | 0x0000-0x0008 | pending, enable and acknowledge for the six sources below; one line into `mip.MEIP` |
| timer | 0x1000-0x1010 | 32-bit microsecond counter (NimBLE's cputime) with a level-sensitive compare on `mip.MTIP`; a read also latches the radio's 24-bit sample stamp |
| HCI mailbox | 0x2000-0x2010 | bytes to and from the host, with an end-of-packet write |
| radio command port | 0x3000-0x3004 | 32-bit command words into the gateware: load a PDU, set the slot, transmit at a sample stamp |
| receive capture | 0x4000-0x4400 | one channel's next frame, optionally only if its start falls in a stamp window; bytes, CRC flag, RSSI, start and end stamps |
| transmit results | 0x5000-0x5004 | the timed transmitter's outcome per frame (sent, late, preempted, ...) |
| RNG | 0x6000 | random bytes |
| AES-128 | 0x7000-0x703C | one-block AES-128 encryption: 15 clocks per key expansion, 53 per block; on images with the AesCcm block also a whole-PDU CCM engine (0x7040-0x75FC) |
| network frames | 0x8000-0x8024 | optional: Ethernet frames to and from the board's USB network interface |

Interrupts on the external line, bit by bit:

| bit | name | when |
|---|---|---|
| 0 | `SOC_IRQ_RX_HDR` | the captured frame's header and length bytes are in the buffer |
| 1 | `SOC_IRQ_RX_END` | the captured frame ended |
| 2 | `SOC_IRQ_RX_WFR` | the capture window closed with no frame |
| 3 | `SOC_IRQ_TX_RES` | a transmit result is waiting |
| 4 | `SOC_IRQ_MBOX_RX` | the host sent bytes |
| 5 | `SOC_IRQ_MBOX_TX` | the mailbox to the host has room |

The core needs RV32IMC with Zicsr, machine mode only. No MMU, PMP or misaligned access is needed.

## How the PHY maps onto the gateware

- **Receivers never turn off.** The gateware runs a receiver on every BLE RF channel from 2402 to 2458 MHz.
  `ble_phy_setchan` selects which channel's frames the capture block hands to the CPU, and which channel the
  transmitter uses. Data channels 27-36 and advertising channel 39 are outside that window.
- **Time is exact.** The microsecond timer advances on every 60th radio sample at 60 MS/s, so a cputime converts
  exactly into the radio's sample stamp and back.
- **T_IFS is done in hardware.** For the reply to a received frame, `ble_phy_tx`, called from inside
  `ble_ll_rx_end`, arms a transmission at the frame's end stamp plus 150 us. The gateware starts it on that
  sample.
- **Receive windows** from `ble_phy_rx_set_start_time` plus `ble_phy_wfr_enable`, or the turnaround after a
  transmission, become the capture block's open and close stamps.
- **AES-CCM** is done by the driver. It encrypts in `ble_phy_tx` before loading the PDU and decrypts and checks
  the MIC at the end of reception, before `ble_ll_rx_end`.

## Transmit power

The gateware scales each BLE frame's samples by an attenuation the driver puts in the frame's `BLE_SET` command
(bits 21:16, 0-63 dB; gateware flag `bletxpwr`, `SOC_X_SYS_STATUS` bit 0). Full scale at the AD9361's
transmit gain is taken as NimBLE's 0 dBm (`BLE_LL_TX_PWR_DBM`) for the LL's level. The per-connection policy uses
the real figure, `SOC_BLE_TXPWR_FULL_DBM` (default +20: the full-scale output referred to our own RX scale, +19.5
+-5.5 dBm from a reciprocity measurement on the development board; re-derive it for another board or gain).

- `ble_phy_tx_power_round/_set/_get` work in 1 dB steps from 0 down to -63 dBm. The LL's level (default 0 dBm,
  NimBLE's vendor command 0xFC02 sets it) is the ceiling for every frame.
- **Advertising, SCAN_REQ, CONNECT_IND** go out at the LL's level; the per-connection policy below does not touch
  them. Legacy advertising takes the level in force when LE Set Advertising Parameters runs (NimBLE latches it in
  the advertising set; LE Read Advertising Physical Channel Tx Power reports the current level), so a host lowers
  advertising power with 0xFC02 and then (re)sends the parameters. Extended advertising's own TX power field is
  not available: `BLE_EXT_ADV` is 0 in `cfg/syscfg.yml` (turning it on changes the commands the host stack uses).
  Active scanning and initiating set the LL's level too, so SCAN_REQ and CONNECT_IND follow 0xFC02. They stay out
  of the policy on purpose: the peer is not yet a connection with an RSSI history, and a lost CONNECT_IND costs a
  whole connection attempt.
- **Per-connection policy** (this NimBLE version has no LE Power Control and sets one global level at each
  connection event, so the hook is in the driver), two rules:
  - *RSSI rule*: at the end of each good-CRC frame in a connection event the driver folds its RSSI into that
    connection's average. Once 4 frames are heard, it attenuates the connection's frames so that the peer receives
    us at `SOC_BLE_TXPWR_TARGET_DBM` (-70 dBm: a -90 dBm sensitivity plus a 20 dB margin). The path loss is
    `SOC_BLE_TXPWR_PEER_DBM` (0 dBm, the peer's own assumed power) minus its RSSI: `att = full + rssi - target -
    peer`. The attenuation stops at `SOC_BLE_TXPWR_MAX_ATT` (24 dB: the deepest cap measured clean against a test
    peripheral, past the clipping knee of our own receiver), rises by at most 1 dB per frame heard, and falls at once.
    With the defaults a peer heard at -55 dBm (a peripheral a few metres away) gets the 24 dB floor; one at -66 dBm or weaker gets less and is heard
    at the target. A connection not heard yet is at full power. (Firmware before this had no full-scale term; the
    workaround there was `peer = -20`. Here that counts full scale twice: keep `peer` the peer's own power.)
  - *Miss rule*: power comes back only on evidence that the peer lost us, never because time passed. A connection
    event is missed when the peer's NESN asks for a frame of ours again (NACK; this covers the peripheral role too,
    whose frame usually ends the event: the central's first frame of the next event answers it). At most one miss
    counts per event. An isolated NACK gives nothing back: from `SOC_BLE_TXPWR_MISS_RUN` (2) NACKed events in a row,
    each adds `SOC_BLE_TXPWR_MISS_STEP` (6 dB) to a per-connection penalty subtracted from the RSSI rule's
    attenuation (never past full power). `SOC_BLE_TXPWR_MISS_FULL` (3) in a row put the connection at full power (the
    penalty becomes the whole attenuation, so it comes back at the decay rate too; fewer than 3 when full power would
    otherwise come later than half the supervision timeout after the peripheral latency). The penalty falls 1 dB per
    `SOC_BLE_TXPWR_MISS_DECAY` (4) clean events (answered and acknowledged), so the connection does not walk straight
    back to the level that just failed.
  - *Empty reply windows are not misses.* Against a test peripheral 23 % of reply windows read empty at every
    attenuation from 0 to 30 dB (most frames at full power), the peer NACKed 6 frames in 27,000, and 12 % of the
    replies we did catch failed CRC: our receiver loses replies, and more power cannot fix that. Counting them as misses pinned the link at 2-3 dB mean attenuation
    instead of the 24 dB floor. Empty windows (and replies that fail CRC) neither break nor extend a NACK run and
    neither reset nor advance the clean count. A reply that fails CRC is not a miss either: the peer synchronised on
    our access address and answered at T_IFS, so it heard us; the SN stays pending, so the peer's next good frame's
    NESN decides (counted apart, `n_miss_crc`).
  - *Silence guard*: a peer that cannot synchronise on us at all sends nothing, so a deep fade shows only as empty
    windows. `SOC_BLE_TXPWR_SILENT_RUN` (8) consecutive events in which the window after our frame stayed empty
    (after the events the peer may skip under its peripheral latency; fewer when half the supervision timeout after
    the latency is shorter: at 30 ms / 720 ms that half is 12 events) put the connection at full power through a
    separate guard penalty. It falls `SOC_BLE_TXPWR_SILENT_BACK` (3 dB) per answered event, so a trip that was our
    receiver's doing costs a few events. With our receiver missing 22 % of replies at random a trip is about
    0.22^8 per event (3 in 10^6 events in the native test, once in ~8 hours at 33 events/s). A reply that fails CRC
    ends the run (the peer is listening).
  - Not counted by either rule: deaf channels (no receiver, data channels 27-36), frames the arbiter refused or the
    LL cancelled, and the central's frame missed at the start of an event (as peripheral: an empty anchor window is
    our receiver's loss; the central's NESN says whether it got our last frame). Empty windows are still counted by
    cause (`n_miss_wfr`, inside `n_miss` = wfr + nack) for telemetry.
- **Switch**: syscfg `SOC_BLE_TXPWR_POLICY` (on by default), and the port's vendor command 0xFFF1
  (`ble/transport`). With no parameters it only reads. With 1, 3, 4, 5 or 10 bytes it sets: policy
  on or off, target dBm (int8), the peer's assumed dBm (int8), the floor in dB, and the RSSI line: slope in dB per
  code x 256 (uint16 LE, 1..1023) and offset in dB at code 0 x 256 (int32 LE, -200..+50 dB). The 5-byte form is the
  4-byte one plus our full-scale output in dBm (int8, -40..+40); only it sets that. A new line remaps the
  stored per-connection RSSI averages, so the RSSI rule sees the new scale at once. Any other length or an
  out-of-range value answers 0x12 and changes nothing. A 41-byte form, `0x80` then 40 int8, loads the
  per-RF-channel RSSI corrections in dB (index = RF channel, 2402 + 2n MHz; -32..+32), added after the line; nothing
  else changes (the stored averages follow at the averaging rate). Command Complete returns 87 bytes (older
  firmware: the first 12, or the first 66):

  | bytes | field |
  |---|---|
  | 0 | hw: the image has the TX scale |
  | 1 | policy on |
  | 2, 3 | target dBm, the peer's assumed dBm (int8) |
  | 4 | floor dB |
  | 5 | the LL's attenuation (0xFC02 level) |
  | 6 | the last connection frame's policy attenuation |
  | 7 | the last frame's attenuation |
  | 8..11 | n_fade: trips to full power (`SOC_BLE_TXPWR_MISS_FULL` NACKs in a row, or the silence guard), uint32 LE |
  | 12..13 | RSSI slope, dB per code x 256, uint16 LE |
  | 14..17 | RSSI offset, dB at code 0 x 256, int32 LE |
  | 18 | RSSI average of the connection the last frame went to or came from, dBm (int8; 0x7F = none) |
  | 19 | frames in that average (saturates at 255) |
  | 20 | that connection's penalty in force, dB: the larger of the miss penalty (NACK runs) and the silence guard's |
  | 21 | that connection's RSSI-rule attenuation before the penalty, dB (frames go out at max(0, [21] - [20])) |
  | 22..25 | n_miss: missed connection events by cause (67..70 + 71..74), all connections, uint32 LE; only the NACKs feed the miss penalty |
  | 26..65 | the per-RF-channel RSSI corrections, dB, int8 |
  | 66 | full-scale output, dBm (int8) |
  | 67..70, 71..74 | n_miss split by cause: empty reply window (silence guard only), NESN NACK (uint32 LE each; their sum is n_miss) |
  | 75..78 | n_miss_crc: replies to our frames that failed CRC (not misses), uint32 LE |
  | 79..82 | n_conn_tx: connection-event frames that went out, all connections, uint32 LE |
  | 83..86 | conn_att_sum: their attenuations summed, dB, uint32 LE (wraps; differences over a window give the mean) |

  Bytes 79..86 mark connection frames, which the gateware's own transmit results cannot tell apart: those count
  adverts and SCAN_REQs sent during a connection together with the connection frames.

  The miss rule's and the silence guard's knobs are syscfg only. Turning the policy off clears the per-connection state (bytes 18..21).
- **Without the gateware scale** (an older image) only 0 dBm exists: `_round` returns 0, `_set` below 0 dBm
  is refused and counted, and turning on the policy answers 0x11 (unsupported). Nothing reports a level the radio
  does not produce.
- RSSI: BleRx's log code (8 codes per octave of amplitude) on a straight line, dBm = (code x slope + offset) / 256.
  The default line is a host-side over-the-air calibration of the development board, fitted at receive gain 40
  near the LO (0.7499 dB per code, -99.41 dB at code 0, within 0.68 dB over codes 40..131 on RF channel 13), plus a per-RF-channel
  correction for the calibration's ~9 dB tilt across the band (defaults: the gain-40 residuals, so every channel is
  within 1 dB of the calibration). The host re-fits both for the gain in use and sends them with the 10- and 41-byte
  0xFFF1 forms (best at start-up, after a firmware load and on every gain change).

`make txpwr-test` is a unit test of the policy: the driver compiled with the LL and MMIO stubbed and driven through
its real ISRs (both rules, both roles, the not-counted cases, the 0xFFF1 reply; cases T1-T9). `make smoke` checks the
vendor commands and the attenuation in each `BLE_SET` (advertising at the 0xFC02 level, latched at Set Advertising
Parameters), with and without the scale (`--no-txscale`).

## LL privacy

The controller keeps a resolving list (`BLE_LL_CFG_FEAT_LL_PRIVACY` 1, `BLE_LL_RESOLV_LIST_SIZE` 8): LE Add /
Remove Device To / From Resolving List, Clear, Read Size, Read Local / Peer RPA, Set Address Resolution Enable,
Set RPA Timeout and Set Privacy Mode are NimBLE's own code, as are own-RPA generation (from the local IRK, rotated
on the RPA timeout) and the use of resolved identities in the scan filters, initiator and advertiser.

What NimBLE needs from the port is the nRF AAR's job: the index of the IRK that resolves the received PDU's first
address (AdvA, or ScanA / InitA in SCAN_REQ / CONNECT_IND), asked from the LL's RX-end handlers through
`ble_hw_resolv_list_match()`. Here that is software (`ble_hw.c`, `include/ble/soc_rpa.h`):

- `ble_phy_isr_rx_end` offers each good-CRC frame on the advertising access address (`soc_rpa_rx`). Only a random
  address (TxAdd) with the RPA mark (top bits 01) is kept, and only while the LL has resolution switched on
  (`ble_phy_resolv_list_enable`) and the list holds a peer IRK.
- The address is resolved on the LL's first `match()` for that frame: ah(IRK, prand) for each IRK on the list,
  one AES-128 block each on the SoC's AES block (`aes128_encrypt`, key reloaded per IRK).
- The answer, hit or miss, goes into a 16-entry cache keyed by the address (`SOC_RPA_CACHE_SIZE`), so an RPA heard
  again (the next advertising channel, the next event) costs a lookup. Misses matter most: most RPAs nearby
  are phones that are not on the list. Any list change empties the cache.
- The driver's IRK list follows the LL's order (entries with a peer IRK first), so an index names the same entry
  in both.

`make smoke` runs `test/privacy_smoke.py`: the resolving list commands, local RPAs checked against `cryptography`,
and resolution of ADV_INDs injected into the simulated SoC's capture block (`SOC_RX_INJECT`, `arch/native/sim.c`):
the Core specification's ah() sample RPA reported as its public identity, a stranger's RPA and a static address
as on air, network and device privacy modes, and our own advertising from a rotating RPA. `make rpa-bench` checks
the driver's list on the RV32 simulator, software and AES-block builds, and prints the cost per frame.

## Peripheral role

`BLE_ROLE_PERIPHERAL` is on: connectable advertising (ADV_IND, ADV_DIRECT_IND) and connections as peripheral are
NimBLE's own code. The PHY gives the peripheral what it gives the central, plus one thing: the LL calls
`ble_phy_rx_set_start_time()` at the anchor minus the window widening, and `ble_phy_wfr_enable()` with the window
length. The capture block's open / close stamps are that window (open = anchor - widening + RXA, close = open + the
window); a frame whose SOF falls inside it starts the event, `rx_hdr` stamps it, and NimBLE re-syncs its anchor
from that stamp (`ble_ll_conn_periph_set_last_anchor`). The first event after CONNECT_IND uses the transmit window
(1.25 ms after the CONNECT_IND + WinOffset, WinSize long) the same way. The reply to the central goes out at T_IFS
by the same BLE_AT path as a SCAN_RSP. Peripheral latency is LL scheduling only: skipped events never reach the PHY.

On a channel no receiver hears (data channels 27-36), `rx_set_start_time` arms nothing and the WFR fires at the
window's end: the event is missed as if the central had been silent. The supervision timeout covers it; at a
quarter of the channels deaf, a 7.5 ms link with a 720 ms timeout never comes close.

Vendor command 0xFFF2 (below) counts the peripheral's windows: anchor windows armed, frames that arrived in them,
empty windows, windows on deaf channels, transmit windows, replies at T_IFS as peripheral, the widest window asked
for, and the anchor error (the received SOF stamp against the expected anchor, sum and largest). Central events
started and those armed too late are counted too.

`make air-test` (`test/conn_air.py`) runs two native builds on a simulated air (`arch/native/sim.c` with
`SOC_AIR_FD`, `test/airsim.py`): a Bumble central on one, a Bumble peripheral with a GATT service on the other, both
over HCI. Frames go out at BLE_AT, and a capture block hears them if it is armed on that channel and access
address with the SOF inside its window; the coordinator runs one virtual clock across both. The test: a full
channel map (24 % of the peripheral's windows on deaf channels, the link holds), the core channel map, GATT read /
write / notify with a 247-byte MTU and data length 251 asked (128 granted on the Aes128 page), a connection
parameter update to 15 ms with latency 4 (about one anchor window per five central events), LE Secure Connections pairing and encrypted traffic, a bond
with IRKs, then a reconnection with both sides on RPAs and address resolution on (the advertiser's AdvA and the
CONNECT_IND's InitA resolved through each side's resolving list), encrypted with the bonded key, and a supervision
timeout when the central stops. CPU time costs no virtual time there, so T_IFS is not measured by it: the
peripheral's T_IFS path is measured on the core instead (Verilator against a scripted central, table below).

`make enc-air` (`test/enc_air.py`, part of `make air-test`, run once with page 7 modelled as AesCcm and once as
Aes128) covers the encryption procedures the pairing test does not: encryption started from the central's host with
a fixed LTK and its EDIV / Rand (no pairing; the peripheral's host answers the LTK request), the first encrypted
frames on air checked against a session key computed independently from the LTK and LL_ENC_REQ / RSP, 251-byte
encrypted PDUs both ways, a key refresh (LL_PAUSE_ENC, a second LTK, Encryption Key Refresh Complete on both hosts,
the new session key on air), a MIC failure (one frame corrupted on air: the receiver ends the link with 0x3D at once,
the other side times out), and long encrypted frames answered with long ones at T_IFS. It runs with the simulator's
CPU-time cost model on (`SOC_SIM_COST=1`, `arch/native/sim.c`): the process's clock moves on by the core's measured
time for the receive path (34.2 us), each AesCcm call (4 us + 0.1 us per byte) and each AES block of the C path
(2.41 us), so 0xFFF2's `enc_max`, `dec_max`, `ifs_max_used_enc`, `ifs_min_lead_enc` and `ifs_late_enc` read what
that arithmetic gives and a reply the core could not arm in time is refused as late here too. The model is three
measured numbers, not the code's own timing: the Verilator benches and 0xFFF2 on the board stay the authority.
Results (cost model on): AesCcm, 247 + 247 bytes at T_IFS: 91.6 us used, 52.9 us left; C path, 144 + 144 bytes:
135.4 us used, 9 us left; C path, 247 + 247 bytes: late (see "Encryption"). Since the data length cap the C path
grants 128 octets: 128 + 128 bytes 125.8 us used, 18.7 us left, and the 251-byte burst runs at 132 bytes on air. A
third run, `--ccm c --aes-ns 4000` (the AES block made slow, so 128 + 128 no longer fit), checks the empty-PDU
fallback: the link holds and both bursts arrive.

## Timing budget

| measurement | value | how it was measured |
|---|---|---|
| interrupt entry to the first register access | 60 clocks at 120 MHz | Verilator, the SoC with a trivial handler |
| end of a SCAN_REQ to the SCAN_RSP's transmit command | 25.6 us (3,075 clocks) of the 150 us T_IFS; 30.6 us (3,673 clocks) with the peripheral role, privacy and the RSSI telemetry | Verilator, the SoC running this firmware |
| end of the central's frame to the peripheral's reply transmit command (unencrypted, empty replies) | 32.4 / 34.2 / 36.6 us min / mean / max over 29 connection events | Verilator, the SoC running this firmware against a scripted central |
| the same on an AesCcm image: the whole PDU through the gateware engine (`soc_ccm_pdu`) | 6.7 / 22.7 / 29.2 us encrypt, 6.6 / 22.5 / 29.1 us decrypt + MIC | Verilator, VexRiscv with the AesCcm block running `ccm_hw.c` |
| CCM (encrypt, or decrypt + MIC check) of a 27 / 183 / 251-byte payload on the AES block | 19.4 / 64.5 / 84.3 us (first call 27.7 us at 27 bytes) | Verilator, VexRiscv with the AES block running `ccm_hw.c` |
| the same, instruction-set simulation | about 16 / 51 / 68 us | `test/bench_ccm.py` (assumed cache and IO costs: about 20 % low against the core) |
| CCM of a 27-byte PDU in software | about 93 us | the same simulator, software AES with caches |
| resolving a new RPA against 1 / 8 IRKs on the AES block | about 8 / 37 us | the same simulator (`make rpa-bench`) |
| the same RPA again (cache hit) / an address that is not an RPA | about 2.3 / 0.9 us | the same simulator |

Software CCM leaves too little of the T_IFS budget for an encrypted reply, which is why the AES block exists.
With it, an encrypted T_IFS reply fits whenever one of the two frames is empty or short (decrypt 251 bytes + an
empty reply is about 115 us of the 144.5 us, with the base of about 29.5 us), but not when both carry
long payloads (about 163 us for 183 + 183 bytes): see "Encryption".
A new RPA against a full list (8 IRKs) adds about 37 us before a SCAN_REQ or CONNECT_IND is armed, inside the
150 us T_IFS together with the 25.6 us above; software AES would need about 97 us for the same.
`XCVR_PROC_DELAY_USECS` is 400 us, the lead the scheduler gives the PHY before an event.

## Encryption

`BLE_LL_CFG_FEAT_LE_ENCRYPTION` is on: the LL's encryption procedures (LL_ENC_REQ / RSP, START_ENC, pause / resume,
LTK request) are NimBLE's own. The driver does the CCM: `ble_phy_tx` encrypts the payload and appends the MIC before
pushing the frame; `ble_phy_isr_rx_end` decrypts and checks the MIC before `ble_ll_rx_end`, and flags a failure
(`BLE_MBUF_HDR_F_MIC_FAILURE`), on which NimBLE ends the link with 0x3D unless the frame is a retransmission (its
counter no longer matches). Empty PDUs are neither encrypted nor checked. The header mask leaves SN, NESN and MD out
of the authenticated header byte.

`BLE_LL_SUPP_MAX_RX_BYTES` is 247 (cfg/syscfg.yml): an encrypted Length counts the MIC, and the gateware's
data-slot length check (a gateware setting, default 251) cuts anything longer as noise, so the peer is told not to
send more than 247 + 4.

The capture count is 9 bits (`SOC_RXC_STATUS` [15:8] and [3], `SOC_RXC_STATUS_COUNT`): an encrypted 250- or
251-byte payload is 256 or 257 bytes on air with header, length and MIC. A driver that reads only [15:8]
decrypts stale buffer contents for such a frame, and the link ends with a MIC failure.

Timing on the board's core (Verilator, VexRiscv with the AES block, warm caches): encrypt or decrypt + MIC check
takes about 11.7 us + 0.29 us per payload byte (19.4 us at 27 bytes, 64.5 at 183, 84.3 at 251); interrupts are
masked for that long. A reply at T_IFS must be armed within 144.5 us of the received frame's EOF stamp, and the
unencrypted path already takes about 29.5 us (SCAN_RSP, Verilator: 25.6 us before the RSSI-line telemetry; the
peripheral's connection reply 34.2 us mean on the same bench, see "Timing budget"; on air 0xFFF2 below measures
it). So:

- received frame long, reply empty or short (the usual case, including a 176-byte notification): fits;
- both long (more than about 144 bytes each, with data length extension): the reply is late. Before the fixes below,
  `ble_phy_tx` returned `BLE_PHY_ERR_TX_LATE`, the LL ended the connection event, and the next event was the same
  exchange again (the peer resends its unacknowledged long PDU, the reply is the same queued long PDU, late again):
  with both sides streaming long PDUs the peer heard nothing and dropped the link by supervision timeout (`make
  enc-air`, C path, with the cost model: 24 late replies, then 0x08 on the central).

So without the engine the driver does three things (`ble_phy.c`, "CCM without AesCcm's engine"):

- **Data length cap.** `ble_phy_max_data_pdu_pyld` returns 128 when page 7 has no engine (251 with it; 27 with
  AES=sw), and NimBLE takes it as supportedMaxTxOctets and supportedMaxRxOctets (Core Vol 6 Part B 4.5.10), so LE
  Read Maximum Data Length, LL_LENGTH_REQ / RSP and the per-connection connMaxTx/RxOctets never go above it, whatever
  the host asks for. 128 is the largest payload with which decrypt + encrypt both ways fit with 10 % margin by the
  core's measured figures: 34.2 us receive path + 2 x (2 x 8 + 3) x 2.41 us = 125.8 us, x 1.1 = 138.4 of 144.5 us (144
  octets: 135.4 us, x 1.1 = 148.9). On the board's linear fit (11.7 us + 0.29 us per byte) 128 + 128 is 131.8 us. The
  cap is global: unencrypted links on such an image are capped too.
- **Resent PDUs reuse their ciphertext.** A resent PDU carries the same LLID, payload and packet counter (4.5.9; the
  counter moves only when a PDU is acknowledged), so its ciphertext is the same: the driver keeps the last one it
  computed in C and copies it out again (0xFFF2 `enc_reuse`). A PDU whose first encryption came too late then goes out
  at the next attempt for the price of a copy.
- **Empty PDU instead of a late new one** (`BLE_PHY_ENC_TX_FIT`, controller/ble_phy.h). Before the LL takes a new PDU
  off the queue of an encrypted connection it asks `ble_phy_enc_tx_fits(length)`; the driver compares the time left
  before the frame is due (the scheduled start, or T_IFS after the frame just received) with the cost of encrypting
  that payload + 10 %. If it would not fit, the LL sends an empty PDU, which is itself a new PDU (transmitSeqNum, the
  peer acknowledged as usual) and needs no CCM (empty PDUs are never encrypted), and the PDU stays first in the queue
  for the next transmission (0xFFF2 `enc_defer`). A PDU already sent is never swapped: resends keep LLID, SN and
  payload (4.5.9). With the cap this does not fire at the measured timing; it covers what the cap does not (a slower
  core, interrupts in the way).

On an image whose IO page 7 is AesCcm (page 7 CAPS reads "CCM1"; registers `SOC_CCM_*` in
`include/sdrsoc/regs.h`) the driver hands the whole PDU to the gateware CCM engine instead: `ble_phy_init` probes
`soc_ccm_engine()` once, then `ble_phy_tx` and `ble_phy_isr_rx_end` call `soc_ccm_pdu()` (`ccm_hw.c`: key, counter,
IV, header mask to registers, PDU words in, START, poll, words back; the length octet moves by 4 in the engine).
29.2 / 29.1 us per 251-byte direction on the core, so 251 + 251 bytes fit at T_IFS (about 90 of 144.5 us). The ECB
registers are the same, and both paths share `ccm_hw.c`'s key cache, so LE Encrypt and resolving-list lookups between
PDUs reload the session key instead of leaving another key in place. Older images fall back to the C CCM above.

Vendor command 0xFFF2 (`include/ble/soc_phystat.h`; no parameters = read, `0x01` = read and clear) reports the PHY
counters and the timing as measured on the core in sample stamps (60 per us): replies armed at T_IFS (all and
encrypted), encrypted replies refused as late, the least time left before T when BLE_AT went out, the most time from
EOF to BLE_AT on encrypted links, and the longest decrypt and encrypt with their lengths. 51 return bytes: format 1;
u32 tx_good, tx_late, rx_end, rx_crc_err, rx_mic_err, wfr, ifs_n, ifs_enc_n, ifs_late_enc; u16 ifs_min_lead,
ifs_min_lead_enc, ifs_max_used_enc, dec_max, dec_max_len, enc_max, enc_max_len. Then 44 more bytes follow
(95 in all, format still 1, so a reader of the first 51 keeps working): u32 per_win, per_hit, per_empty, per_deaf,
per_txwin, per_ifs, cen_ev, cen_late, per_err_n; i32 per_err_sum; u16 per_win_max_us, per_err_max (see "Peripheral
role"; anchor errors in stamps), then u32 lon_skip, the connection events skipped for a radio-away notice (see
"Radio-away notice"; 99 bytes in all, a reader of the first 95 keeps working), then u32 enc_defer and enc_reuse (see
"Encryption"; 107 bytes in all). The Command Complete is then 113 bytes, so `BLE_TRANSPORT_EVT_SIZE` is 116
(`hci_mbox.c` checks the size at build time).

`make enc-test` is a unit test of the driver's part (the LL stubbed, the AES block modelled; everything twice: on the
Aes128 page and on the AesCcm page, `arch/native/aes_model.c` with the engine modelled, which must take the engine
path; plus the Core spec sample LL_DATA1 / LL_DATA2 and the HCI_LE_Encrypt SK on both): frames against an
independent CCM, loopback, MIC failures (payload, MIC, LLID, counter, direction, key), the header mask, empty PDUs,
27 / 183 / 251-byte payloads (the last one through the 9-bit count), encryption off, an encrypted T_IFS reply and a
late one, 0xFFF2.

## Long packets and the reply at T_IFS

A long PDU answered by a long PDU costs two copies, two CCMs and a push, and it all has to fit in T_IFS beside whatever else the
core is doing. These build options deal with that. All are off by default; `CORESTAT=1` (see "Core health counters") counts
what still comes late.

`MBOX_CHUNK=<bytes>` limits how many HCI bytes one mailbox interrupt moves. Without it a 250-byte ACL packet, either way, holds the
radio's interrupts off for 0.5 to 1.2 ms (Verilator, 120 MHz VexRiscv variants), longer than T_IFS.

`TX_FIT="<us> <ns per octet>"` makes the encrypted-link check (`ble_phy_enc_tx_fits`) count the PDU copy and the push as well as
the CCM. Measured in Verilator: a 251-octet reply takes 133 to 151 us from EOF to BLE_AT after a short frame and up to 176 us
after a long one on the cached 5-stage core, where 144.5 us are allowed, and once late both sides resend the same pair until the supervision timeout.
A PDU that never fits never goes out, so TX_FIT alone needs a shorter data length; with `STAGE=1` it only holds back a PDU
queued in the middle of an event, for one frame.

`STAGE=1` (syscfg `BLE_PHY_TX_STAGE`) takes both CCMs out of the reply. The next data PDU of an encrypted connection is copied
and encrypted while no reply is due (after a reply is armed, at an event's end, or when it is queued); a received data PDU is
read, decrypted and checked after the reply is armed. The acknowledgment depends on the CRC alone, as before: the LL acts
on the MIC in its task. A prepared PDU is sent only if the LL asks for exactly it, under the packet counter it was made for;
the LL alone moves the counter (ble_phy.c, "Encrypted data PDUs prepared ahead"; test/enc_test.c `staging`).
With `MBOX_CHUNK=16 TX_FIT="25 450"`, 247 octets answered by 247 take about 95 us on the 5-stage core and 115 us on a
cacheless 2-stage one (Verilator).

`STAGE=2` copies the next PDU of a link without encryption out ahead as well. There is no packet counter to name it and no MIC to
show a wrong one, so the LL counts instead (`ble_ll_conn_tx_gen`): up by one at every acknowledged PDU, by two when a connection
ends, the only times it gives a queued mbuf back. While the number stands, the mbuf still holds that PDU.

`PLAIN_FIT=1` (syscfg `BLE_PHY_ENC_TX_FIT` = 2, needs `STAGE=2`) asks "does it still fit?" on links without encryption too, with the
TX_FIT estimate less the CCM. It is meant to be high: the LL asks only before it takes a new PDU, and one taken too early stays
late at every resend. A PDU held back is prepared after the empty one and goes out with the next frame. `plain_defer` and
`plain_run` (0xFFF6 page 1) count refusals and the most in a row; a long run means that even a prepared PDU does not fit.

### Two gateware properties the driver allows for

The capture block ends a receive window when the clock equals CLOSE. The window for a reply is armed from the "sent" interrupt; served more
than about 200 us late (a long mailbox handler) it armed a CLOSE that had gone by, and the connection event stayed open until the 24-bit
clock came round, 280 ms later, with nothing sent or scheduled. `rx_arm` now moves such a CLOSE just ahead of the clock; `close_late`
(0xFFF6 page 1) counts them. The native simulator compares for equality too.

The first gateware's transmit bank counts bytes in 8 bits, 0 standing for 256. An encrypted PDU is header 2 + payload + MIC 4, so 250
octets (256 bytes) go out whole and 251 (257 bytes) as a single byte; and a BLE_AT refused as late leaves its bytes in the
bank. On such an image the controller offers 250 octets and the driver empties the bank before the next push (`tx_discard`). An image
with `SOC_X_SYS_STATUS` bit 1 has neither fault: 251 octets, no discard. The driver reads the bit; no build option.

## What has run on air

Measured on the development board (a Kintex-7 FPGA with an AD9361 transceiver), with a PC BLE host talking HCI
to this controller:

- legacy advertising on channels 37 and 38;
- scanning, and connections as central;
- GATT discovery, read, write and notifications;
- LE Secure Connections pairing and link encryption;
- bonding: reconnection encrypted with the stored key;
- two concurrent connections.

## Building

Native, against the simulated SoC:

```
make native
make smoke          # HCI bring-up, LE Encrypt against the cryptography package, advertising and scanning,
                    # transmit power (vendor commands, BLE_SET attenuation), also against an image without the scale,
                    # and LL privacy against injected advertising PDUs
make txpwr-test     # the per-connection transmit power policy, the driver with the LL stubbed
make enc-test       # the driver's link-layer encryption, the LL stubbed (Aes128 and AesCcm pages)
make air-test       # two builds on a simulated air: connections (conn_air.py), encryption procedures and T_IFS
                    # under the CPU-time cost model (enc_air.py, AesCcm and C path), the radio-away notice
make enc-air        # enc_air.py alone
SOC_SIM_AESCCM=1 make smoke   # the same smoke test with page 7 modelled as AesCcm (CAPS "CCM1", the CCM engine)
make test           # 400 random CCM vectors against cryptography's AESCCM, software and AES-block paths
make rpa-bench      # the resolving list on the RV32 simulator: checks and cycles per frame (after make rv32)
make air-test       # two native builds on a simulated air: Bumble central and peripheral, GATT, pairing, privacy,
                    # then the radio-away notice on a 7.5 ms connection (alone: make lonotice-air)
make lonotice-test  # the radio-away notice's rules: validation, the window, clear_in, max_safe
```

`test/otrcp_native.py` runs OpenThread's own host program, `ot-cli`, against `make otrcp-libs native-otrcp`: two nodes that form a network,
the receive calibration, time stamps, factory diagnostics. It has no make target, since OpenThread's posix build is not part of this one.
The firmware on the soft core itself, simulated with its gateware, is under `../gateware` (README.md there, Tests).

For the soft core, with `gcc-riscv64-unknown-elf` 14.2.0 and `picolibc-riscv64-unknown-elf` 1.8.10 (Debian
and Ubuntu packages):

```
make rv32           # build/rv32/sdrsoc-ll.bin, loaded into the SoC's RAM at address 0
make rv32 AES=sw    # software AES and CCM, for a SoC without the AES block
```

The build needs Python 3.11 with PyYAML and systemrdl-compiler ("The hardware contract"), the tests also the `cryptography` package. The Makefile finds its own directory, so
it also works as `make -f <tree>/firmware/Makefile rv32` from anywhere, for example when this tree is a submodule of
another project. `NIMBLE`, `OT_SRC` and `LWIP_SRC` default to the submodules under `ext/`, and `OUT` to `build/` next to
the Makefile. All can be overridden, for example `OUT=/path/to/out`.

The default rv32 build is about 64.5 KB of text and 28 KB of data and bss including a 4 KB stack: about 93 KB
of the 256 KB RAM. The peripheral role accounts for about 3.1 KB of the text, LL privacy for about 5.5 KB of
the text and 0.9 KB of bss, and the radio-away notice for about 1.5 KB of the text. `__FILE__` strings in assert messages are recorded relative to NimBLE's root or this directory through
`PREFIX_MAP`, so the image does not depend on where the tree is checked out.

Board identity is a set of build options, all empty by default so the tree carries no board's addresses:

```
make rv32 PUBLIC_ADDR=0x02AABBCCDDEE                  # public BD_ADDR at boot (else the host sets it with 0xFFF0)
make rv32 NET_MAC=0x02,0,0,0,0,1 NET_ULA=0xfd,0x12,0x34,0x56,0x78,0x9a,0,0   # the network page's addresses
make rv32 FW_TAG=myboard-ll                           # the name at the start of the 0xFFF3 build id
```

## Core health counters

`make ... CORESTAT=1` (default off: not compiled in) adds vendor command **0xFFF6** (`include/sdrsoc/corestat.h`,
`src/corestat.c`; `make corestat-smoke`): is the core fast enough for what it runs. Three pages: the core (time asleep,
longest stretch with interrupts off and where, longest handler, oldest event on the link layer's queue, longest event, stack
never used, watchdog kicks), the radio and the HCI mailbox (late replies with and without encryption, frames armed too
late, least lead of a central's frame, mailbox and queue levels, drops, fewest free buffers), and the OpenThread RCP (frame end
to its first Spinel byte, request to GO, ring levels, drops, transmit results). A second parameter byte 1 restarts the maxima after the
read. A panic also leaves a record in the last 64 bytes of RAM (`__panic_rec` in `arch/rv32/soc.ld`), which survives a hold and a firmware load, and sends HCI
Hardware Error (0xA0 assert, 0xA1 trap) before the core stops.

## Host-silence timer

When the host stack talks to the controller over a network link, a host process that dies sends no HCI Reset,
and the controller would go on advertising or holding connections for nobody. `hci_mbox.c` therefore resets the
link layer, exactly as HCI Reset does, once no host packet has arrived for `SOC_HCI_HOST_SILENCE_US` (30 s) after
one did. No event goes to the host. A live host keeps the timer fed with a harmless periodic command. Vendor
command 0xFFF3 returns the timer period, the resets it made, the host packets since boot and the build id.
`make silence-smoke` checks it on a native build with a 2 s period.

## Network page

On a SoC built with the frame path to the board's USB network interface (`SOC_X_NET_*`), `net/soc_net.c` makes the
board plug and play over IPv6: router advertisements (router lifetime 0, so never a default router) carrying the
ULA prefix `SOC_NET_ULA_PREFIX` on RFC 4861's schedule (`net/ra_sched.c`: the first three within 33 s of start-up,
then every 66-200 s at random; solicitations answered 0-0.5 s later, unicast to a soliciting host), and neighbour
discovery (R flag set: the node sends advertisements) and echo for `<prefix>::1`. Echo to ff02::1 is left to the
board's fabric responder. It runs on the link layer's event queue with static buffers only. Without the page it
stays off. `make ra-test` checks the timing on the host.

`make ... LWIP=1` (lwIP 2.2.1, BSD-3-Clause, `ext/lwip`) builds `net/net_lwip.c` +
`net/soc_lwip.c` instead: the same router advertisements byte for byte and on the same schedule (lwIP has no
router-side neighbour discovery, so that part stays ours; its neighbour advertisements get the R flag on the way
out), with lwIP answering neighbour discovery and echo for `<prefix>::1`, sending MLD reports, and providing UDP. IPv6 only, no TCP: about +16 KB code and +7 KB RAM. `MDNS=1` adds lwIP's mDNS / DNS-SD
responder (`MDNS_HOST`, default `sdrsoc`; `MDNS_SERVICES`, e.g. `"_etherbone._udp:60368"`; about +14 KB code, and
an 8 KB stack), which needs a fabric that passes UDP to ff02::fb to the core. Echo and neighbour solicitations for
the link-local address are left to the fabric (filtered before lwIP), so nothing is answered twice.
`make lwip-test LWIP=1 [MDNS=1]` runs the stack on the host against vectors built from the RFCs;
`make lwip-bench LWIP=1 MDNS=1` prints cycles and stack per path on RV32IM in the ISS.
With `MDNS=1`, lwIP's probes and announcements leave one record set per packet, one packet per poll of the link
layer's event queue (`net/net_lwip.c`, linked with `-Wl,--wrap=mdns_send_outpacket`): lwIP builds them as one packet
with every record, which held the queue for ~4 ms per announcement; split, the longest is ~0.4 ms in the ISS
(`lwip-bench` fails above 0.5 ms). `net/soc_string.c` replaces picolibc's byte-loop `memset` / `memcpy` with word
loops in the LWIP=1 rv32 builds (the mDNS responder clears a 260-byte name buffer for every name it handles).

`make ... LWIP=1 TCP=1` (default off) also builds lwIP's TCP: two connections, a window of two segments, and an echo
service on port 7 to try it with. About 15 KB of code and 6 KB of RAM on RV32. The gateware has to pass TCP for the
board's address to the core (off by default there too). Tried on a board once (27 KB echoed back intact, repeatedly,
beside a live Bluetooth controller and Thread radio); what it does to link-layer timing under load is not measured.

## Limits

- One receive capture: the link layer sees one channel at a time, although the gateware hears all of them.
- Data channels 27-36 and advertising channel 39 are outside the radio window. As central the host should mask
  those channels. As peripheral about a quarter of connection events are missed when the central uses them.
- The peripheral role has run only in simulation (the air simulator and the Verilator bench), not on air yet.
- LE 1M only. No 2M, Coded PHY, extended or periodic advertising, ISO, or channel sounding.
- LL privacy covers legacy advertising PDUs only (extended advertising is off). The resolving list is
  checked in simulation only (advertising PDUs, and a reconnection on RPAs in `make air-test`); no private-address
  peer has been resolved on air yet.
- The RNG is a ring-oscillator TRNG with von Neumann debiasing and SP 800-90B health tests in the fabric. Its
  min-entropy is still to be measured on the board, and there is no DRBG conditioner in firmware yet.
- RSSI is a straight-line fit of the host's calibration (see "Transmit power"); the host re-sends it per gain, and
  the receive calibration block ("Receive calibration") moves it with the gain in between. The gain motion is a
  model (the noise figure falls about 1 dB per dB of gain), not a measurement per gain step.
- The manufacturer ID is NimBLE's default.

## Receive calibration

Every RSSI the core reports, the BLE driver's and the 802.15.4 radio port's (`otrcp/`), comes from a scale built
into the firmware for one receive gain. `src/rxcal.c` holds one block of numbers both use, so they follow the gain the
receivers run at and the corrections the host measured (`include/sdrsoc/rxcal.h`):

- `ref_gain`: the gain index (the AD9361's full-table index) at which the built-in scales and the values below hold.
  The BLE line set with 0xFFF1 is taken as fitted at this gain.
- the gain motion: when the receivers run at another gain, every dBm figure moves by `gain_q8 x (live - ref_gain)`,
  clamped to `[delta_min_q8, delta_max_q8]` (dB x 256). The defaults (-1 dB per step, at most 37 dB down) follow the
  receiver's noise figure, which falls about dB for dB as the gain rises, down to the chip's own figure. The live gain
  is the gateware's gain register (`X_OTR_RXGAIN` on IO page 9: `[6:0]` gain, `[31]` valid), when the image has one
  and flag `FOLLOW_HW` is set. Otherwise the live gain is unknown and nothing moves.
- `zoff_q8` and `zch[11]`: dB added to the built-in 802.15.4 scale (channels 11-21), e.g. a measured correction.
- `floor_dbm`, `sens_dbm`: the channel-13 noise floor and the receive sensitivity at `ref_gain`.

The 802.15.4 port uses it for the frame RSSI, `otPlatRadioGetRssi`, energy scans and
`otPlatRadioGetReceiveSensitivity` (sensitivity + motion). It also converts OpenThread's CCA energy threshold to the
energy register's code (cfg 25) on the same scale. The threshold is clamped to 6 dB above the noise floor (the floor
plus motion, tilted per channel like the built-in offsets): a threshold taken literally below the floor would make
every CCA busy. The code is re-computed before a transmission when the threshold, the channel or the calibration
changed. OpenThread's host reads the sensitivity once, when it enables the radio, so a new sensitivity reaches the
host only after the next enable (an RCP reset or restoration). The RSSI it uses for link quality follows at once.

Defaults when nothing was pushed: `ref_gain` 40, `FOLLOW_HW`, -1 dB per step, clamps -37 / +127 dB, `zoff` 0,
floor -66 dBm, sensitivity -68 dBm. On an image without the gain register this reproduces the built-in scales exactly.

**Vendor command 0xFFF4** (`ble/transport`). No parameters: read. One byte `0xFF`: back to the
defaults. 23 bytes set the block:

| bytes | field |
|---|---|
| 0 | flags: bit 0 `FOLLOW_HW`, the others 0 |
| 1 | `ref_gain`, 0..127 |
| 2..3 | `gain_q8`, int16 LE, -1024..1024 |
| 4..5, 6..7 | `delta_min_q8` (<= 0), `delta_max_q8` (>= 0), int16 LE |
| 8..9 | `zoff_q8`, int16 LE, -16384..16384 |
| 10..20 | `zch`, int8 per channel 11-21, -32..32 |
| 21, 22 | floor, sensitivity, dBm (int8, -127..0) |

A 26-byte set is the block followed by the 802.15.4 transmit power rule's inputs (below): byte 23 `tx_mode` (bit 0
`APPLY`, the others 0) and bytes 24..25 `p_full_x10` (int16 LE, -100..400, or 0x7FFF for the built-in figure). A
23-byte set leaves those two as they are. Anything else, or a value out of range, answers 0x12 and changes nothing.
Command Complete returns 55 bytes, the first 34 being what firmware before the transmit part returned:

| bytes | field |
|---|---|
| 0 | version (1) |
| 1..23 | the block as stored, in the layout above |
| 24 | the gateware's gain register: `[7]` valid, `[6:0]` gain; 0 when the image has none |
| 25 | the live gain in use; 0xFF = unknown (no motion) |
| 26..27 | the motion now, dB x 256, int16 LE |
| 28, 29 | sensitivity and channel-13 floor now, dBm (int8) |
| 30..33 | accepted sets since boot, uint32 LE |
| 34 | version of the transmit part (1) |
| 35 | `tx_mode` as stored |
| 36 | state: bit 0 the rule runs (the 802.15.4 radio port is up on an image with the transmit scale), bit 1 it acts, bit 2 `P_full` came from the host |
| 37..38 | `P_full` in use, dBm x 10, int16 LE |
| 39..54 | uint32 LE each: transmissions through the rule, those it would attenuate, those it attenuated, the sum of the would-be attenuation in dB |

A host sends the block whenever its own calibration or the gain changes; the gain register covers the moves in
between. `make smoke` checks the command, `make txpwr-test` (T10) the BLE line's motion, and the native 802.15.4 model
has `SOC_Z_RXGAIN=g[,ms,g2]` to drive the gain register.

**The 802.15.4 transmit power rule** (`otrcp/src/radio.c`, on an image with the 802.15.4 transmit scale) attenuates a
unicast to a peer heard recently by `clamp(P_full + rssi(peer) - P_peer - target, 0, floor)` dB, rounded to the nearest
dB, and fills the gateware's automatic-ACK table the same way. `P_full` is the full-scale output referred to this
receiver's RSSI scale, so it travels with the block that defines that scale: the host's measured figure once it sends
one, else the built-in assumption. `tx_mode` without `APPLY` (the default, and after `0xFF`) makes the rule OBSERVE:
it computes and counts every decision, but frames and ACKs go at full scale. OpenThread's own transmit power, once
OpenThread sets one, is a ceiling in both modes. `make otrcp-bench` checks both modes against the host's formula.

## Radio-away notice

On an SDR the receive window can leave the BLE band for a while: the host retunes the local oscillator to visit
another band, and while it is away the gateware mutes the core's BLE frames. Without warning, the controller would
transmit into the mute, wait out a receive window per event, count the silent events against the peer in the
transmit power policy, scan blind, and could open a connection whose first events land in the excursion. The host
knows each excursion in advance, so it tells the controller first with **vendor command 0xFFF5**: "the radio leaves
in `lead_us` from now, for `dur_us`". This is the timeslot idea of Nordic's MPSL and of ESP32's coexistence
scheduler, booked over HCI because the other radio user is the host.

Over the window `[receipt + lead, receipt + lead + dur)` the controller:

- skips every connection event (central and peripheral) whose air time overlaps the window, including one that would
  straddle its start. The event counter and the supervision timer advance as for an event that was not held, but
  nothing reaches the PHY, so the transmit power policy sees neither a miss nor an empty window. Skips are counted:
  0xFFF5 `skipped` since boot, 0xFFF2 `lon_skip` until cleared;
- drops advertising events that overlap it (as if preempted), stops scanning and initiating at its start and resumes
  them at its end;
- sends no CONNECT_IND whose first connection event would land in it (initiating carries on and connects after);
- lets a connection event that was already under way when the notice arrived run to its planned end.

A newer notice replaces the one held, CANCEL ends it at once (connections resume at their next event), and HCI Reset
clears it. A window longer than a connection's supervision margin still goes ahead: the link may time out, and the
reply's `max_safe_us` says beforehand how long a window every connection survives.

Parameters, 12 bytes, little-endian:

| bytes | field |
|---|---|
| 0 | version, 1 |
| 1 | flags: bit 0 CANCEL (over now: lead and dur ignored), bit 1 OPEN (no planned end: dur ignored), bits 2-7 zero |
| 2 | seq, echoed in the reply |
| 3 | reserved, 0 |
| 4..7 | `lead_us`, 0..1,000,000 |
| 8..11 | `dur_us`, 1..10,000,000 unless OPEN or CANCEL |

Anything else answers 0x12 with no return parameters and changes nothing. Command Complete returns 15 bytes:

| bytes | field |
|---|---|
| 0 | version (1) |
| 1 | seq |
| 2 | connections held |
| 3..6 | `clear_in_us`, uint32 LE: from receipt until the controller's own activity that is under way, or due and ending before the window opens, is over (0 for CANCEL). The host moves no earlier than max(lead, clear_in) |
| 7..10 | `max_safe_us`, uint32 LE: the longest window that keeps every connection inside its supervision timeout with one connection interval of margin, counted from when each last received a packet; 0xFFFFFFFF with no connection |
| 11..14 | `skipped`, uint32 LE: connection events skipped for notices since boot |

The window is held through NimBLE's external-state API (`BLE_LL_EXT`) with `BLE_LL_EXT_SCHED_BLOCK`, a small
controller addition: the scheduler asks `ble_ll_ext_sched_blocked()` before each item starts and before a central
places a new connection, and drops a blocked item exactly as it would drop a preempted one; for the window the link
layer sits in `BLE_LL_STATE_EXTERNAL`, from which the scanner does not resume. Items are judged one at a time when
they come due, so a CANCEL or a newer notice takes effect at the next event. The command runs in the LL task through
NimBLE's own vendor command table (`src/lonotice.c`), because it reads the link layer's state. `make lonotice-test`
checks the rules, `make smoke` the command and the pauses of advertising and scanning, and `make lonotice-air` a
7.5 ms connection on the simulated air: a 60 ms window on either end skips 8 or 9 events, the gap on air matches the
count, the link holds; an OPEN window cancelled after 150 ms resumes within one interval; initiating waits for the
CANCEL; a 1.5 s window ends the link with a supervision timeout, as `max_safe_us` warned.

## Related projects

- The PHY and DSP blocks are in Amaranth HDL at <https://github.com/davidar/amaranth-sdr>.
- The radio's gateware around the SoC and the host software are not public yet.

## OpenThread's RCP beside the controller (`otrcp/`)

`make otrcp-libs`, then `make native-otrcp` / `rv32-otrcp`, build one firmware with NimBLE's controller and
OpenThread's own radio co-processor (`ot-rcp`, Spinel over HDLC-lite). It runs on hardware. OpenThread runs as one event on the LL's NPL
queue (`otrcp/src/system.c`), so every BLE interrupt pre-empts it; its interrupt handlers only latch and post. The
platform layer (`otrcp/src/radio.c`) drives the gateware's 802.15.4 MAC with the same command words a host-side RCP
uses and reads IO page 9 (`otrcp_regs.h`, generated: "The hardware contract" above): an RX capture ring, the MAC result
FIFO, energy registers, a TX-buffer owner flag, an LO-away bit, a free-running 64-bit microsecond clock and a second byte mailbox for Spinel. `otPlatReset` resets
OpenThread only, never the core. The native build adds an 802.15.4 model (`arch/native/ieee802154_model.c`: the MAC
behind the command words, a UDP "air" between several firmware processes, capture replay) and puts Spinel on a pty or
on stdio, so OpenThread's POSIX host attaches with `spinel+hdlc+forkpty://`. `make otrcp-bench` measures the
platform's cycles and interrupt-masked windows in `tools/rv32sim.py`. RSSI, energy, sensitivity and the CCA threshold
follow the receive calibration block ("Receive calibration").

A received frame's timestamp (`mRxInfo.mTimestamp`, the end of the SFD) is its SOF stamp minus the receiver's
latency, in 60 MS/s samples, rounded down to the microsecond. The latency depends on how the gateware was built:
`SOC_OTR_SOF_LATENCY_CHAN` (2052 samples, a receiver per channel behind the channel bank) or
`SOC_OTR_SOF_LATENCY_ZFOLD` (2317, one receiver time-shared across the bank's channels, every frame event 4.42 us
later). The platform reads the image's feature word `SOC_X_OTR_FLAGS2` once at start and takes the folded value when
`SOC_OTR_FLAGS2_ZFOLD` is set; an image without the register reads 0, the unfolded value. The native model takes the
word from `SOC_Z_FLAGS2` and prints, at exit, the last captured frame's end of SFD beside the firmware's stamp (on the
core's timer, exact; on the radio clock, where the model's two clock reads may fall a microsecond or more apart).

### Acknowledgements made by the firmware (`SWACK=1`)

By default the radio answers on its own: the 3-byte acknowledgement from the receiver, the Enhanced one from the Thread
block, with this driver feeding both their tables. With `SWACK=1` the driver makes them itself and the radio only sends
them: `otrcp/src/swack.c` parses the received header and builds either form (the Enhanced one with its auxiliary
security header and MIC-32, the CSL IE and a link-metrics IE), and the receive interrupt in `radio.c` takes each frame
off the ring, answers it if it asks, and arms the bytes on the timed transmitter for 192 us after the frame's last
symbol. The radio's automatic acknowledgement and the Thread block's Enhanced-ACK flag stay off; the block is still
needed for its timed transmitter (`CAPS` ZTHREAD), and on a radio without it the build behaves as without `SWACK`.

What changes for the rest of the driver: frames reach the loop through a 4-entry queue filled by the interrupt, each
with what was sent for it (Frame Pending, secured, key index, frame counter); the frame counter is the firmware's
alone; a frame of ours waits for an armed acknowledgement to leave the air before it takes the transmitter. Not
answered, and counted in `otrcp_stats`: a frame that arrives while a timed frame of ours is armed (`swack_busy`: the
transmitter holds one frame), one a key or security level rules out (`swack_refused`), and one armed too late
(`swack_late`: the interrupt was held off, for instance by an encrypted BLE reply, whose masked window can exceed the
slack).

`make swack-test` checks the builder against a reference written from the standard (5,000 random frames).
`make otrcp-bench SWACK=1` runs the driver path in the ISS against the same reference: bytes and MIC, the armed time,
the forwarded frame's metadata, results. Cost there: 9.4 us of interrupt for the 3-byte form, 36 to 42 us for a secured
Enhanced ACK (cached core; the ISS runs about a fifth fast against Verilator), of the 192 us plus the frame's own
length that the standard allows. On the core in Verilator (`gateware/tests/test_otrcp.py`) the 3-byte form is armed
26.8 us after the frame's EOF.

On a board, as a router on a Thread network of commercial routers: 330 echo requests to two neighbours, all
answered, and of the 600 frames they sent back with an acknowledgement request one was retried. The same firmware with
the transmitter's time word left out: 194 of 207 retried. Every frame there was of the 2006 form, so the Enhanced ACK,
its CSL and link-metrics IEs, and the two counted collisions above have run in simulation only.
