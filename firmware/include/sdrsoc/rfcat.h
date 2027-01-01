/* SPDX-License-Identifier: MIT */
/* An RfCat-protocol endpoint on the soft core (src/rfcat_ep.c, src/rfcat_bits.c, net/soc_udp.c): rflib and other
 * RfCat clients send raw FSK frames through the SoC's GFSK transmitter (the raw path: CMD_PUSH bytes + CMD_GO_RAW).
 *
 * The protocol is RfCat's EP5 message framing (app u8, cmd u8, length u16 little-endian, payload; the device's replies
 * start with '@'), carried one message per UDP datagram on RFC_PORT_MSG. Its modem model is the 62-byte radio register
 * image of a TI CC2511 at XDATA 0xDF00 (PARTNUM 0x91, so rflib computes with its 24 MHz reference). RFC_PORT_PDU takes
 * bare frames: one datagram = one frame's data bytes, sent with the register image as it stands (GNU Radio's Socket
 * PDU block in UDP mode, netcat, any script).
 *
 * Register semantics: TI SWRS055G (CC2510Fx/CC2511Fx data sheet) sections 13.5, 13.8, 13.9, 13.13 and 13.18; CRC: TI
 * DN502 (SWRA111E); whitening: TI DN509 (SWRA322). Protocol facts (message codes, the XMIT layout, what PEEK / POKE /
 * PING return) were read in atlas0fd00m's rfcat (BSD-3-Clause); none of its code is here.
 *
 * Nothing but the CC2511's own registers: a client needs no knowledge of this endpoint. What the register image cannot
 * say is fixed (RFC_LEAD symbols of carrier before a frame; 2 Mbit/s is not reachable through DRATE). A refusal is told
 * in the XMIT reply and as an RfCat debug string.
 */
#ifndef SDRSOC_RFCAT_H
#define SDRSOC_RFCAT_H
#include <stdint.h>
#include "sdrsoc/rfcat_limits.h"   /* generated: RFC_CW_RUN_US, RFC_CW_DEV_MIN_<r>, the transmitter's CW class (src/rfcat.toml) */

#define RFC_PORT_MSG 5030u
#define RFC_PORT_PDU 5031u

/* RfCat message codes (rflib const.py) */
#define RFC_APP_SYSTEM 0xFFu
#define RFC_APP_DEBUG 0xFEu
#define RFC_APP_NIC 0x42u
#define RFC_SYS_PEEK 0x80u
#define RFC_SYS_POKE 0x81u
#define RFC_SYS_PING 0x82u
#define RFC_SYS_STATUS 0x83u
#define RFC_SYS_POKE_REG 0x84u
#define RFC_SYS_GET_CLOCK 0x85u
#define RFC_SYS_BUILDTYPE 0x86u
#define RFC_SYS_BOOTLOADER 0x87u
#define RFC_SYS_RFMODE 0x88u
#define RFC_SYS_COMPILER 0x89u
#define RFC_SYS_PARTNUM 0x8Eu
#define RFC_SYS_RESET 0x8Fu
#define RFC_SYS_CLEAR_CODES 0x90u
#define RFC_SYS_SERIAL 0x91u
#define RFC_SYS_LED_MODE 0x93u
#define RFC_NIC_RECV 0x01u
#define RFC_NIC_XMIT 0x02u
#define RFC_NIC_LONG_XMIT 0x0Cu
#define RFC_NIC_LONG_XMIT_MORE 0x0Du
#define RFC_DEBUG_CMD_STRING 0xF0u
/* XMIT reply codes (rfcat firmware global.h RC_*): the reply's first byte is 1 (sent) or one of these */
#define RFC_RC_TX_DROPPED 0xECu
#define RFC_RC_TX_ERROR 0xEDu
#define RFC_RC_BLOCKSIZE 0xEEu
#define RFC_RC_MODE 0xEFu
#define RFC_RC_BUF_NA 0xFEu
#define RFC_RC_BUF_SIZE 0xFFu

/* the register image */
#define RFC_IMG_BASE 0xDF00u
#define RFC_IMG_LEN 0x3Eu
#define RFC_RFST 0xDFE1u
enum {
    RFC_SYNC1, RFC_SYNC0, RFC_PKTLEN, RFC_PKTCTRL1, RFC_PKTCTRL0, RFC_ADDR, RFC_CHANNR, RFC_FSCTRL1, RFC_FSCTRL0,
    RFC_FREQ2, RFC_FREQ1, RFC_FREQ0, RFC_MDMCFG4, RFC_MDMCFG3, RFC_MDMCFG2, RFC_MDMCFG1, RFC_MDMCFG0, RFC_DEVIATN,
    RFC_AGCCTRL2 = 0x17, RFC_AGCCTRL1 = 0x18,
    RFC_PA_TABLE0 = 0x2E, RFC_PARTNUM = 0x36, RFC_VERSION = 0x37, RFC_LQI = 0x39, RFC_RSSI = 0x3A, RFC_MARCSTATE = 0x3B
};
#define RFC_PARTNUM_CC2511 0x91u
#define RFC_MARC_IDLE 0x01u
#define RFC_MARC_RX 0x0Du
#define RFC_MARC_TX 0x13u
#define RFC_ST_SRX 0x02u
#define RFC_ST_STX 0x03u
#define RFC_ST_SIDLE 0x04u

/* reason codes (the XMIT reply's second byte, the debug event's text) */
enum rfc_reason {
    RFC_OK = 0,
    RFC_R_FREQ,          /* the carrier is not a whole MHz (within RFC_FREQ_TOL_HZ) */
    RFC_R_WINDOW,        /* the carrier is more than RFC_WINDOW_MHZ from the LO */
    RFC_R_BAND,          /* the occupied band leaves 2400-2483.5 MHz */
    RFC_R_RATE,          /* the symbol rate is not 250 k / 500 k / 1 M / 2 M (within 1 %) */
    RFC_R_DEV,           /* the deviation is outside the modulator's 1..255 steps */
    RFC_R_MOD,           /* ASK/OOK, 4-FSK or a reserved format (no amplitude path); 2-FSK / MSK with the strict flag */
    RFC_R_FEC,           /* FEC / interleaving is not implemented */
    RFC_R_FORMAT,        /* PKT_FORMAT other than normal, or the CC2400 CRC */
    RFC_R_LENGTH,        /* bad length / offset, or infinite length mode */
    RFC_R_BIG,           /* more than RFC_MAX_AIR_BYTES bytes on air (the transmitter's buffer) */
    RFC_R_AIRTIME,       /* longer than RFC_MAX_AIR_US on air (the transmitter's raw-frame watchdog) */
    RFC_R_CW,            /* CW-like: one frequency held longer than 160 us, or modulation index below 0.25 */
    RFC_R_REPEAT,        /* repeat forever, or repeat with variable length */
    RFC_R_BUSY,          /* the transmit buffer stayed busy (OpenThread or the host held it) */
    RFC_R_LO_AWAY,       /* the LO is away from home (an LO visit): try again later */
    RFC_R_NO_OWNER,      /* this SoC has no transmit-buffer owner flag (IO page 9): nothing is sent */
    RFC_R_GUARD,         /* a guard cut the frame (watchdog, duty, reset, LO away, channel) */
    RFC_R_LOST,          /* the transmitter never went idle after the frame */
    RFC_R_EMPTY,         /* nothing to send */
    RFC_R_UNSUPPORTED,   /* a command this endpoint does not implement */
    RFC_R_NO_RX,         /* this radio has no receiver for it (no capture RFC_RX_CAPTURE) */
    RFC_R_SYNC,          /* receive without a sync word: nothing to find a frame by */
    RFC_R_N
};

/* limits of the raw path (the radio: 128-byte TX buffer; TxGuard's raw-frame watchdog 3 ms, kept to 2.5 ms; the RF
 * permit's 2.4 GHz band; GO_RAW's carrier = whole MHz offset from the LO modulo 60) */
#define RFC_MAX_AIR_BYTES 128u
#define RFC_MAX_AIR_US 2500u
#define RFC_WINDOW_MHZ 28
#define RFC_FREQ_TOL_HZ 2000
#define RFC_BAND_LO_KHZ 2400000u
#define RFC_BAND_HI_KHZ 2483500u
#define RFC_DEV_UNIT_MHZ 3906250u     /* 250 kHz / 64, in mHz */
#define RFC_LEAD 2u                   /* unmodulated carrier symbols before a frame (the modulator's least) */
#ifndef RFC_LO_MHZ
#define RFC_LO_MHZ 2440               /* build option RFCAT_LO_MHZ: the transmitter's LO */
#endif

/* ---- the pure pipeline (src/rfcat_bits.c; no SoC access: host-testable) ----------------------------------------- */
struct rfc_frame {
    uint8_t rate;                     /* GO_RAW [7:6]: 0 1 Mbit/s, 1 2 Mbit/s, 2 500 kbit/s, 3 250 kbit/s */
    uint8_t dev;                      /* deviation in 250/64 kHz steps (1..255) */
    uint8_t step;                     /* GO_RAW [5:0]: carrier offset from the LO in MHz, modulo 60 */
    uint8_t lead;
    uint8_t approx;                   /* 1: 2-FSK or MSK sent as GFSK BT 0.5 */
    uint8_t cw;                       /* 1: refused as CW-like */
    int32_t mhz;                      /* the carrier */
    uint32_t air_us;
    uint32_t go;                      /* the CMD_GO_RAW word */
    uint16_t n;                       /* bytes to push, each sent LSB first (bit-reversed from the CC11xx order) */
    uint8_t bytes[RFC_MAX_AIR_BYTES];
};
/* img: the 62-byte image; data/len/repeat/offset: an XMIT request (len 0: the first data byte is the length) */
int rfc_build(const uint8_t *img, int32_t lo_mhz, const uint8_t *data, uint32_t dlen,
              uint32_t len, uint32_t repeat, uint32_t offset, struct rfc_frame *out);
uint16_t rfc_crc16(const uint8_t *p, uint32_t n, uint16_t crc);   /* x16 + x15 + x2 + 1, MSB first (DN502) */
void rfc_pn9(uint8_t *p, uint32_t n);                             /* XOR with the PN9 sequence from all ones (DN509) */
/* The receiver's settings for the image: the radio's command words, to send in this order (the last switches it on), and what the
 * endpoint must know of the frames it gets. RFC_OK or the reason it cannot hear this (RFC_R_...); the carrier may be anywhere in
 * the window. The words (opcode [31:24], field [23:20], value [19:0]):
 *   1, 2  phase increment [15:0], [31:16]: (carrier - LO) / SAMPLE_HZ turns a sample, as a fraction of 2^32, taken out
 *   3, 4  the sync word, [15:0] and [31:16], bit k = the k-th on air
 *   5     whitening: [8:0] mask, [17:9] seed of a right-shifting LFSR (PN9: 0x108, 0x00F), 0 = none
 *   6     [9:0] bytes of a fixed frame, or the most of a variable one; [13:10] where the length byte is
 *   7     [7:0] the length byte's mask, [15:8] bytes after those it counts
 *   0     [0] on, [7:4] ratio code, [10:8] gain code, [11] a byte's bit 7 first, [12] fixed length, [13] midpoints,
 *         [14] the sync word has 16 bits */
struct rfc_rx {
    uint32_t words[8];
    uint8_t variable;                 /* the first byte is the length of what follows it */
    uint8_t rate;                     /* the rate code, as GO_RAW's */
    uint8_t crc;                      /* two CRC bytes end the frame */
    uint16_t len;                     /* fixed: the data bytes */
    int32_t hz;                       /* the carrier from the LO */
    uint8_t append;                   /* PKTCTRL1.APPEND_STATUS: two status bytes follow the data (rfc_rx_status) */
    uint8_t cs;                       /* carrier sense (MDMCFG2 [2], with an absolute threshold): frames weaker than the radio's
                                         threshold + cs_db are not told */
    int8_t cs_db;
};
int rfc_rx_config(const uint8_t *img, int32_t lo_mhz, struct rfc_rx *out);
/* A frame's strength in dBm as the RSSI register has it (13.10.3): a signed byte in steps of 0.5 dB, RFC_RX_RSSI_OFFSET_DB above
 * the level (the chip's RSSI_offset: a client takes it off). It ends at 127 and -128. */
uint8_t rfc_rx_rssi(int dbm);
/* the two bytes APPEND_STATUS puts after a frame: RSSI, then [7] the CRC was checked and held, [6:0] LQI (always 0: no estimate) */
void rfc_rx_status(int dbm, int crc_ok, uint8_t *two);
const char *rfc_reason_name(int r);
void rfc_image_reset(uint8_t *img);                               /* SWRS055G 13.18 reset values (+ PARTNUM, MARCSTATE) */

/* ---- the endpoint (src/rfcat_ep.c) -------------------------------------------------------------------------------- */
struct rfc_stats {
    uint32_t msgs, bad_msgs, replies, xmit, sent, refused, pdus, busy_retries, guard, lost, events;
    uint32_t reasons[RFC_R_N];
    uint32_t rx_on, rx_frames, rx_crc_bad, rx_cut, rx_no_peer;   /* receive: switched on, frames told to the client, of them with a
                                                                    wrong CRC, frames cut at the longest length (not told), and frames
                                                                    with nobody to tell */
    uint32_t rx_weak;                /* frames below the carrier-sense threshold (not told) */
    int32_t rx_dbm, rx_cs_dbm;       /* the last frame's strength and the threshold it met, dBm */
};
extern struct rfc_stats rfc_stats;
void rfcat_init(void);
/* one UDP datagram to the board on RFC_PORT_MSG or RFC_PORT_PDU (net/soc_udp.c) */
struct soc_udp_peer {
    uint8_t mac[6], ip[16];           /* the sender */
    uint16_t port;
    uint8_t local_ip[16];             /* the address it sent to (our link-local or ULA): replies come from it */
    uint16_t local_port;
};
void rfcat_udp_input(const struct soc_udp_peer *peer, const uint8_t *p, uint32_t n);

/* ---- UDP on the frame path (net/soc_udp.c; used by net/soc_net.c and net/net_lwip.c) ----------------------------- */
void soc_udp_init(const uint8_t mac[6], const uint8_t ll[16], const uint8_t ula[16]);
/* a received IPv6 frame (Ethernet header first): 1 if it was UDP to one of our ports (consumed), else 0 */
int soc_udp_input(const uint8_t *f, uint32_t len);
/* send a datagram to the peer, from the address and port it sent to; 1 = queued, 0 = the transmitter is full */
int soc_udp_send(const struct soc_udp_peer *peer, const uint8_t *p, uint32_t n);
/* provided by the network backend: one frame as SocFrames takes it (2 zero bytes, then the frame); 1 = taken */
int soc_net_frame_out(const uint32_t *words, uint32_t len);
#endif
