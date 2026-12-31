/* SPDX-License-Identifier: MIT */
#ifndef SOC_SWACK_H
#define SOC_SWACK_H
/* 802.15.4 acknowledgements built by the core's firmware, for a radio that sends a prepared frame at a sample stamp
 * and leaves the reply to software. Nothing here touches a register: bytes in, bytes out (src/swack.c). */
#include <stdbool.h>
#include <stdint.h>
#include "aes128.h"

#define SWACK_MAX 64u                   /* the longest acknowledgement, without its FCS */
#define SWACK_IES_MAX 16u               /* header IEs after the CSL IE */

/* What an acknowledgement needs of the received frame's MAC header (IEEE 802.15.4-2015 7.2). */
struct swack_mhr {
    uint8_t ftype, sec, ar, ver, seqp, dmode, smode, seq;
    bool has_pan;                       /* the frame carries a PAN ID (its source's, else its destination's) */
    uint8_t pan[2];
    uint8_t src[8];                     /* as on air; a short address in [0..1] */
    uint8_t sec_level, kim, key_index;  /* of a secured frame */
};

/* f: the PSDU without its FCS. False when the frame ends inside the fields named above. */
bool swack_parse(const uint8_t *f, unsigned len, struct swack_mhr *h);

/* The 2006 acknowledgement for sequence number `seq`. Returns its length, 3. */
unsigned swack_imm(uint8_t seq, bool pending, uint8_t out[3]);

struct swack_enh {
    bool pending;
    const struct aes128 *key;           /* the key the frame's key index names; NULL: none */
    const uint8_t *ext;                 /* this radio's extended address, most significant byte first */
    uint32_t fcnt;                      /* the frame counter this acknowledgement takes */
    bool csl;                           /* a CSL IE with the two values below */
    uint16_t csl_phase, csl_period;
    const uint8_t *ies;                 /* more header IEs, complete, or NULL */
    uint8_t ies_len;                    /* at most SWACK_IES_MAX */
};

/* The Enhanced Acknowledgement for a frame-version-2 frame, laid out as OpenThread's TxFrame::GenerateEnhAck does:
 * frame control (version 2, no source, destination = the frame's source, PAN ID compression iff no PAN ID), the
 * sequence number, the frame's PAN ID, its source address; for a secured frame an auxiliary header (level 5, key
 * identifier mode 1, e->fcnt, the frame's key index); the header IEs; for a secured frame the MIC-32.
 * out: SWACK_MAX bytes. Returns the length without the FCS, or 0 when no such acknowledgement can be made (another
 * frame version, no sequence number, no source address, a security level or key mode other than those, no key). */
unsigned swack_enh(const struct swack_mhr *h, const struct swack_enh *e, uint8_t *out);
#endif
