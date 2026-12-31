/* SPDX-License-Identifier: MIT */
/* 802.15.4 acknowledgements built by the core's firmware (include/swack.h). */
#include <string.h>
#include "swack.h"

static unsigned alen(unsigned mode) { return mode == 2 ? 2u : mode == 3 ? 8u : 0u; }

bool swack_parse(const uint8_t *f, unsigned len, struct swack_mhr *h)
{
    if (len < 3) {
        return false;
    }
    unsigned fc = f[0] | f[1] << 8;
    unsigned comp = (fc >> 6) & 1, seqsup = (fc >> 8) & 1;
    h->ftype = fc & 7;
    h->sec = (fc >> 3) & 1;
    h->ar = (fc >> 5) & 1;
    h->dmode = (fc >> 10) & 3;
    h->ver = (fc >> 12) & 3;
    h->smode = (fc >> 14) & 3;
    bool v2 = h->ver == 2, dp = h->dmode >= 2, sp = h->smode >= 2, both_ext = h->dmode == 3 && h->smode == 3;
    bool dpan, span;
    h->seqp = !(v2 && seqsup);
    if (v2) {                                   /* 802.15.4-2015 Table 7-2 */
        if (dp && sp) dpan = both_ext ? !comp : true;
        else if (dp) dpan = !comp;
        else if (sp) dpan = false;
        else dpan = comp;
        span = sp && !comp && !(dp && both_ext);
    } else {
        dpan = dp;
        span = sp && !comp;
    }
    unsigned o = 2u + (h->seqp ? 1u : 0u);
    unsigned o_span = o + (dpan ? 2u : 0u) + alen(h->dmode);
    unsigned o_src = o_span + (span ? 2u : 0u);
    unsigned o_aux = o_src + alen(h->smode);
    if (o_aux > len) {
        return false;
    }
    h->seq = h->seqp ? f[2] : 0;
    h->has_pan = dpan || span;
    memset(h->pan, 0, sizeof h->pan);
    if (h->has_pan) {
        memcpy(h->pan, &f[span ? o_span : o], 2);
    }
    memset(h->src, 0, sizeof h->src);
    memcpy(h->src, &f[o_src], alen(h->smode));
    h->sec_level = h->kim = h->key_index = 0;
    if (h->sec) {
        if (o_aux + 1 > len) {
            return false;
        }
        unsigned sc = f[o_aux];
        unsigned o_key = o_aux + 1u + ((v2 && (sc >> 5 & 1)) ? 0u : 4u);    /* frame counter suppression */
        h->sec_level = sc & 7;
        h->kim = (sc >> 3) & 3;
        if (h->kim == 1) {
            if (o_key + 1 > len) {
                return false;
            }
            h->key_index = f[o_key];
        }
    }
    return true;
}

unsigned swack_imm(uint8_t seq, bool pending, uint8_t out[3])
{
    out[0] = (uint8_t)(0x02u | (pending ? 0x10u : 0u));
    out[1] = 0;
    out[2] = seq;
    return 3;
}

/* CCM* with M = 4, L = 2 and no payload: the MIC over a (802.15.4-2015 9.3; B.4) */
static void mic32(const struct aes128 *k, const uint8_t n[13], const uint8_t *a, unsigned alen_, uint8_t mic[4])
{
    uint8_t x[16], s[16];
    x[0] = 0x49;                                /* Adata, M = 4, L = 2 */
    memcpy(&x[1], n, 13);
    x[14] = x[15] = 0;
    aes128_encrypt(k, x, x);
    x[0] ^= (uint8_t)(alen_ >> 8);
    x[1] ^= (uint8_t)alen_;
    for (unsigned i = 2; alen_; i = 0) {
        for (; i < 16 && alen_; i++, alen_--) {
            x[i] ^= *a++;
        }
        aes128_encrypt(k, x, x);
    }
    s[0] = 0x01;
    memcpy(&s[1], n, 13);
    s[14] = s[15] = 0;
    aes128_encrypt(k, s, s);
    for (unsigned i = 0; i < 4; i++) {
        mic[i] = x[i] ^ s[i];
    }
}

unsigned swack_enh(const struct swack_mhr *h, const struct swack_enh *e, uint8_t *out)
{
    if (h->ver != 2 || !h->seqp || h->smode < 2 || e->ies_len > SWACK_IES_MAX) {
        return 0;
    }
    if (h->sec && (h->sec_level != 5 || h->kim != 1 || !e->key)) {
        return 0;
    }
    bool ies = e->csl || e->ies_len;
    unsigned fc = 0x02u | (unsigned)h->sec << 3 | (e->pending ? 1u : 0u) << 4 | (h->has_pan ? 0u : 1u) << 6 |
                  (ies ? 1u : 0u) << 9 | (unsigned)h->smode << 10 | 2u << 12;
    unsigned n = 0;
    out[n++] = (uint8_t)fc;
    out[n++] = (uint8_t)(fc >> 8);
    out[n++] = h->seq;
    if (h->has_pan) {
        out[n++] = h->pan[0];
        out[n++] = h->pan[1];
    }
    memcpy(&out[n], h->src, alen(h->smode));
    n += alen(h->smode);
    if (h->sec) {
        out[n++] = 0x0D;                        /* level 5, key identifier mode 1 */
        out[n++] = (uint8_t)e->fcnt;
        out[n++] = (uint8_t)(e->fcnt >> 8);
        out[n++] = (uint8_t)(e->fcnt >> 16);
        out[n++] = (uint8_t)(e->fcnt >> 24);
        out[n++] = h->key_index;
    }
    if (e->csl) {                               /* 802.15.4-2015 7.4.2.3: length 4, element 0x1A */
        out[n++] = 0x04;
        out[n++] = 0x0D;
        out[n++] = (uint8_t)e->csl_phase;
        out[n++] = (uint8_t)(e->csl_phase >> 8);
        out[n++] = (uint8_t)e->csl_period;
        out[n++] = (uint8_t)(e->csl_period >> 8);
    }
    if (e->ies_len) {
        memcpy(&out[n], e->ies, e->ies_len);
        n += e->ies_len;
    }
    if (h->sec) {
        uint8_t nonce[13];
        memcpy(nonce, e->ext, 8);
        nonce[8] = (uint8_t)(e->fcnt >> 24);
        nonce[9] = (uint8_t)(e->fcnt >> 16);
        nonce[10] = (uint8_t)(e->fcnt >> 8);
        nonce[11] = (uint8_t)e->fcnt;
        nonce[12] = 5;
        mic32(e->key, nonce, out, n, &out[n]);
        n += 4;
    }
    return n;
}
