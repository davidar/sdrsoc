/* SPDX-License-Identifier: MIT */
/* The SDR SoC's register map as the NimBLE port expects it.
 *
 * All registers are 32 bits wide, word aligned, in the MMIO window at SOC_MMIO_BASE. Their offsets from there, and
 * the interrupts' bits, are in regs_map.h, which the build generates from gateware/sdrsoc/iface.rdl. This file says what
 * the registers do, and has the bits, the values and the radio's constants. Fields not listed read 0. "W1C" = write one to clear. Time units:
 *   us     the 32-bit microsecond counter (NimBLE's cputime, 1 MHz)
 *   stamp  the radio gateware's 24-bit `now`, one unit per 60 MS/s input sample (the SOF TIME words' time base)
 * Both count the same input strobe: us increments on every 60th strobe, so
 *   stamp == (60 * us + sub) mod 2^24  at all times  (sub = the 0..59 phase, readable)
 * which lets firmware convert between the two exactly.
 */
#ifndef SDRSOC_REGS_H
#define SDRSOC_REGS_H

#ifndef SOC_MMIO_BASE
#define SOC_MMIO_BASE       0x80000000u
#endif
#include "sdrsoc/regs_map.h"

/* ---- interrupt controller (one external line into mip.MEIP; the timer uses mip.MTIP) ---------------------- */
/* SOC_IRQ_PEND            R: pending sources (level, after the per-source W1C latches)
   SOC_IRQ_EN              RW: enable mask
   SOC_IRQ_ACK             W1C: clears latched (edge) sources
     SOC_IRQ_RX_HDR        capture: header + length bytes of the accepted frame are in RXC_BUF
     SOC_IRQ_RX_END        capture: EOF of the accepted frame (RXC_STATUS has crc_ok)
     SOC_IRQ_RX_WFR        capture: window closed with no frame accepted
     SOC_IRQ_TX_RES        BleTimedTx result FIFO (source-55 kind 2) not empty
     SOC_IRQ_MBOX_RX       host -> controller mailbox not empty
     SOC_IRQ_MBOX_TX       controller -> host mailbox has room (below half)
   SOC_SYS_ID              R: SOC_SYS_ID_VALUE */
#define   SOC_SYS_ID_VALUE    0x6D675343u  /* a historical value; the gateware and host software check it */
/* SOC_SYS_SCRATCH
   SOC_X_SYS_STATUS        R: status bits from the radio gateware (0 on images that predate it) */
#define   SOC_X_SYS_ST_BLE_TXSCALE (1u << 0)  /* BLE_SET [21:16] = the frame's attenuation in dB is applied */
#define   SOC_X_SYS_ST_BLE_BANK257 (1u << 1)  /* the timed BLE bank sends 257 bytes, and every BLE_AT / BLE_IFS empties it, refused or not */
/* SOC_X_SYS_WDT_FEED      W: bit k set = one watchdog kick from core index k (0 = B NimBLE LL, 1 = T ot-rcp,
                           2 = N network, 3 spare); the gateware maps each transmitter class to the index
                           that owns it (single-core build: every class on index 0). R: [3:0] the per-index
                           toggles, [8] 1 = present (images whose watchdog the core may feed; 0 elsewhere) */
#define   SOC_X_SYS_WDT_PRESENT (1u << 8)

/* ---- timer --------------------------------------------------------------------------------------------- */
/* SOC_TMR_US              R: us counter; reading it latches SUB and NOW of the same strobe
   SOC_TMR_SUB             R: [5:0] strobes since the last us increment (0..59), latched
   SOC_TMR_NOW             R: [23:0] stamp, latched with US
   SOC_TMR_CMP             RW: mip.MTIP = CMP_EN && (int32)(US - CMP) >= 0
   SOC_TMR_CMP_EN          RW: [0] */

/* ---- HCI mailbox (bytes, H4 framing; the host side is a radio command opcode and a packet-word source) ---- */
/* SOC_MBX_RX              R: [8] valid, [7:0] byte (reading pops when valid)
   SOC_MBX_RX_LEVEL        R: bytes waiting
   SOC_MBX_TX              W: [7:0] byte
   SOC_MBX_TX_SPACE        R: free bytes
   SOC_X_MBX_TX_EOP        W: end of packet: the SoC emits a source-54 kind-2 word with the byte count
   SOC_X_MBX_RX_DROPPED    R: host bytes dropped because the mailbox was full, mod 2^16 */

/* ---- radio command port: words into the radio's command bus (merged with the host's commands) ------------ */
/* SOC_CMD                 W: one 32-bit command word ([31:24] opcode); a FIFO paces PUSH3 spacing
   SOC_CMD_SPACE           R: free FIFO entries */

/* ---- BLE receive capture: one slot's frames into CPU-readable memory, with an optional time window ---------- */
/* SOC_RXC_CTRL            RW: [0] enable, [12:8] slot (BLE position = RF channel n), [16] windowed
   SOC_RXC_OPEN            RW: [23:0] stamp: first SOF stamp accepted (windowed mode)
   SOC_RXC_CLOSE           RW: [23:0] stamp: no SOF at or after this; at CLOSE with none -> RX_WFR
   SOC_RXC_ARM             W: [0] arm (take the next matching frame), [1] disarm
   SOC_RXC_STATUS          R: [1:0] state 0 idle 1 armed 2 receiving 3 done, [3] bit 8 of the byte count,
                              [4] crc_ok, [5] wfr, [15:8] bytes in BUF (low 8 bits; up to 264 with [3]),
                              [31:16] dropped (frames that ended while not armed) */
#define SOC_RXC_STATUS_COUNT(st) ((((st) >> 8) & 0xFFu) | (((st) >> 3) & 1u) << 8)
/* SOC_RXC_SOF             R: [23:0] SOF stamp of the captured frame
   SOC_RXC_EOF             R: [23:0] EOF stamp (the `now` BleTimedTx's BLE_IFS would use)
   SOC_RXC_RSSI            R: [15:0] BleRx rssi (log code, as in the SOF word)
   SOC_RXC_BUF             R: 264 bytes: PDU header, length, payload [, MIC], as dewhitened bytes */
#define SOC_RXC_BUF_LEN     264

/* ---- The radio's other captures: one for each receiver, or group of receivers, that the radio lists besides the BLE positions.
 * SOC_X_SYS_CAPTURES says how many there are (0 on a radio without any). Capture k, 1 up, has the registers of the BLE capture
 * at SOC_X_CAP(k, SOC_X_CAP_...), and works the same way, but for its interrupt: SOC_X_IRQ_CAP is up while any of them that is
 * enabled is done, and comes down when it is armed again or stopped. Which capture hears what is the radio's to say. -------------- */
/* SOC_X_SYS_CAPTURES      R: [3:0] how many
     SOC_X_IRQ_CAP         level: an enabled capture is done
   SOC_X_CAP_CTRL          RW: [0] enable, [12:8] position, [16] windowed
   SOC_X_CAP_OPEN          RW: [23:0] stamp
   SOC_X_CAP_CLOSE         RW: [23:0] stamp
   SOC_X_CAP_ARM           W: [0] arm, [1] disarm
   SOC_X_CAP_STATUS        R: as SOC_RXC_STATUS (SOC_RXC_STATUS_COUNT gives the bytes); [4] is what the receiver said at the end
   SOC_X_CAP_SOF           R: [23:0] stamp
   SOC_X_CAP_EOF           R: [23:0] stamp
   SOC_X_CAP_RSSI          R: [15:0] the receiver's code
   SOC_X_CAP_INFO          R: [5:0] positions, [17:8] bytes the buffer holds, [27:24] kind (0: a frame at a time); 0: no such capture
   SOC_X_CAP_BUF           R: the frame's bytes */
#define SOC_X_CAP(k, reg)   ((reg) + 0x800u * ((k) - 1))
#define SOC_X_CAP_INFO_BYTES(info) (((info) >> 8) & 0x3FFu)

/* ---- BleTimedTx results (source 55 kind 3 + kind 2 word pairs, taken off the packet stream into a FIFO) ------ */
/* SOC_TXR_POP             R: [31] valid, [23:16] status (SOC_ST_*), [15:8] arm seq; pops
   SOC_TXR_T               R: [23:0] T of the popped result */

/* ---- random bits: ring-oscillator TRNG in the fabric ------------------------------------------------------- */
/* SOC_RNG                 R: [31] valid, [7:0] byte; pops (von Neumann debiased ring-oscillator bits)
   SOC_RNG_STAT            R: [0] RCT fail [1] APT fail (sticky) [2] rings on [3] raw mode [4] raw word ready
                           [5] a raw word was dropped (FIFO full) since the last SOC_RNG_STAT write
                           [6] settling: rings off, or still discarding after the last enable
                           [15:8] byte FIFO level [31:16] ones in the last 65536 raw bits;
                           W: [0] clear the health flags, [1] rings on, [2] raw mode (SOC_RNG bytes = raw bits)
   SOC_RNG_RAW             R: pops one 32-bit word of raw (undebiased) bits; check SOC_RNG_STAT[4] first
   SOC_RNG_DEC             RW: [3:0] log2 raw-bit decimation: one raw bit per 2^n clocks (reset 6)
   SOC_RNG_SETTLE          RW: [11:0] raw-bit sample instants discarded after each enable (reset 128;
                           the first kept bit is the ring state (n+1) * 2^dec clocks after the enable)
   SOC_RNG_MASK            RW: [7:0] per-ring enables (reset 0xFF), frequency counter: [10:8] ring,
                           [11] on (reset 0), [15:12] window = 2^(10 + n) clocks (reset 8)
   SOC_RNG_FREQ            R: [31] valid, [23:0] (ring / 32) rising edges in the last window:
                           f_ring = count * 32 * 120 MHz / window */
#define SOC_RNG_DEC_DEFAULT 6       /* the first setting whose raw bits passed SP 800-90B's IID tests */

/* ---- AES-128 encryption block (Aes128, built on the secworks AES core) -------------------------------------
 * Word i of KEY/BLOCK/RESULT = bytes 4i..4i+3 of the 16-byte value, byte 4i in bits [7:0]: four 32-bit stores of a
 * buffer in memory order. Write KEY only while READY. CTRL requests queue until the core is idle (INIT before
 * NEXT), so KEY, BLOCK, CTRL = INIT|NEXT, then one VALID poll is a complete one-block encryption.
 * Measured (Icarus): INIT -> READY 15 clocks, NEXT -> VALID 53 clocks. */
/* SOC_AES_KEY0            W: KEY0..3 at 0x7000..0x700C (reads 0)
   SOC_AES_BLOCK0          RW: BLOCK0..3 at 0x7010..0x701C
   SOC_AES_CTRL            W: [0] INIT (expand KEY), [1] NEXT (encrypt BLOCK) */
#define   SOC_AES_CTRL_INIT   (1u << 0)
#define   SOC_AES_CTRL_NEXT   (1u << 1)
/* SOC_AES_STATUS          R: [0] READY (idle, nothing queued), [1] VALID (RESULT = E(KEY, BLOCK)) */
#define   SOC_AES_ST_READY    (1u << 0)
#define   SOC_AES_ST_VALID    (1u << 1)
/* SOC_AES_ID              R: 0x41455331 "AES1"
   SOC_AES_RESULT0         R: RESULT0..3 at 0x7030..0x703C (0 while not VALID) */
#define SOC_AES_SIZE        0x40

/* ---- AES-CCM engine on the same page (AesCcm, a build option of the SoC). AesCcm keeps the 16 SOC_AES_* registers above (ID "AES1"; CTRL INIT is
 * accepted and does nothing) and adds a whole-PDU BLE CCM engine. On Aes128 images CAPS and everything below read 0:
 * test CAPS == SOC_CCM_ID_CCM1 before use. BUF holds {header, length, payload, [MIC]} as 32-bit words (byte 4i+j in
 * bits [8j+7:8j]), the layout of SOC_RXC_BUF and of ble_phy.c's txbuf; writes while BUSY are dropped. ---------- */
#define SOC_CCM_KEY0        SOC_AES_KEY0     /* W: KEY0..3: the CCM key (SK) and the ECB key */
#define SOC_CCM_ECB_BLOCK0  SOC_AES_BLOCK0   /* RW: ECB input */
#define SOC_CCM_ECB_CTRL    SOC_AES_CTRL     /* W: [1] NEXT */
#define SOC_CCM_ECB_STATUS  SOC_AES_STATUS   /* R: [0] READY, [1] VALID */
#define SOC_CCM_ID          SOC_AES_ID       /* R: 0x41455331 "AES1" */
/* SOC_CCM_CAPS            R: 0x43434D31 "CCM1" when the CCM engine is there, else 0 */
#define SOC_CCM_ECB_RESULT0 SOC_AES_RESULT0  /* R: RESULT0..3 */
/* SOC_CCM_CNT0            RW: packetCounter[31:0]
   SOC_CCM_CNT1            RW: [6:0] packetCounter[38:32], [7] directionBit
   SOC_CCM_IV0             RW: IV octets 0..3 (octet 0 in [7:0])
   SOC_CCM_IV1             RW: IV octets 4..7
   SOC_CCM_CTRL            W: [0] START, [1] DECRYPT, [2] LENUPD (ignored while busy) */
#define   SOC_CCM_CTRL_START  (1u << 0)
#define   SOC_CCM_CTRL_DECRYPT (1u << 1)
#define   SOC_CCM_CTRL_LENUPD (1u << 2)
/* SOC_CCM_STATUS          R: [0] BUSY [1] DONE [2] MIC_OK [3] MIC_FAIL [4] LEN_ERR, [31:16] clocks */
#define   SOC_CCM_ST_BUSY     (1u << 0)
#define   SOC_CCM_ST_DONE     (1u << 1)
#define   SOC_CCM_ST_MIC_OK   (1u << 2)
#define   SOC_CCM_ST_MIC_FAIL (1u << 3)
#define   SOC_CCM_ST_LEN_ERR  (1u << 4)
#define   SOC_CCM_ST_CLOCKS(s) ((s) >> 16)
/* SOC_CCM_HMASK           RW: [7:0] AAD mask of the header octet (reset 0xE3)
   SOC_CCM_IRQ_EN          RW: [0] irq = DONE & IRQ_EN (the line is not routed to the CPU: poll)
   SOC_CCM_BUF             RW: PDU buffer, 128 words (0x7400..0x75FC) */
#define SOC_CCM_BUF_WORDS   128
#define SOC_CCM_ID_AES1     0x41455331u
#define SOC_CCM_ID_CCM1     0x43434D31u
#define SOC_CCM_MAX_ENC_LEN 251

/* ---- SocFrames: the SoC's frame path to the board's USB network interface (CDC-NCM), on images built with it.
 * Frames in both directions are words of "2 zero bytes, then the Ethernet frame". The page reads 0
 * on SoCs without it (test SOC_X_NET_ID). ------------------------------------------------------------------------ */
/* SOC_X_NET_ID            R: SOC_X_NET_ID_VALUE */
#define   SOC_X_NET_ID_VALUE  0x6D674E31u  /* a historical value, as SOC_SYS_ID_VALUE */
/* SOC_X_NET_RX_STAT       R: [31] frame ready, [30] discarding a released frame's rest, [15:0] length
   SOC_X_NET_RX_DATA       R: next word of the ready frame (pops; 0 past its end)
   SOC_X_NET_RX_DONE       W: release the ready frame (unread words are discarded)
   SOC_X_NET_RX_OVF        R: [15:0] frames dropped for room, as counted when the ready one was stored
   SOC_X_NET_TX_DATA       W: one word of the outgoing frame
   SOC_X_NET_TX_SPACE      R: [31] a commit is possible, [15:0] free words
   SOC_X_NET_TX_COMMIT     W: [15:0] length: the words since the last commit become a frame (checked)
   SOC_X_NET_COUNT         R: [15:0] frames released, [31:16] frames committed (accepted)
   SOC_X_NET_TX_REJ        R: [15:0] commits rejected
     SOC_X_IRQ_NET_RX      SOC_IRQ_PEND: level, a frame is ready */

/* ---- radio gateware constants mirrored here ------------------------------------------------------------- */
#define SOC_OP_BLE_SLOT     0x12
#define SOC_OP_BLE_PUSH3    0x15
#define SOC_OP_BLE_PUSH1    0x16
#define SOC_OP_BLE_SET      0x17    /* [5:0] slot, [8] slot AA/CRC, [9] guard off, [21:16] attenuation dB (0..63) */
#define SOC_OP_BLE_AT       0x18
#define SOC_OP_BLE_IFS      0x19
#define SOC_OP_BLE_CTL      0x1A
#define SOC_ST_SENT         0
#define SOC_ST_BUSY         1
#define SOC_ST_GUARD        2
#define SOC_ST_LATE         3
#define SOC_ST_PREEMPTED    4
#define SOC_ST_CANCELLED    5
#define SOC_ST_ARMED        6
#define SOC_ST_DONE         7
#define SOC_SRC_BLE0        11      /* packet-word source / CMD_GO slot of BLE RF channel 0 (2402 MHz) */
#define SOC_BLE_RF_SLOTS    29      /* RF channels 0..28 (2402..2458 MHz) have a receiver and can transmit */

/* Latencies in stamps (60 MS/s samples), measured on the board */
#define SOC_TX_LATENCY      7       /* BLE_AT T -> first preamble sample at the radio's TX port */
#define SOC_RX_SOF_LATENCY  2666    /* first sample at the radio's RX port -> SOF stamp (channeliser front end) */
#define SOC_RADIO_EXTRA     87      /* AD9361 + wrapper, TX + RX together (board loopback) */
#define SOC_IFS_PORT_LAT    245     /* receive path EOF + TX_LATENCY, channeliser */
#define SOC_T_IFS           9000    /* 150 us */

#endif
