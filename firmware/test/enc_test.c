/* SPDX-License-Identifier: MIT */
/* Unit test of the link-layer encryption in ble/driver/src/ble_phy.c (README.md "Encryption"): the driver
 * is compiled into this file with the LL, the timer and the MMIO stubbed (the AES block is arch/native/aes_model.c, as
 * in the native build), then driven through its real entry points: ble_phy_encrypt_* as the LL calls them, ble_phy_tx
 * (encrypt + MIC before the push) and ble_phy_isr_rx_hdr / _rx_end (decrypt + MIC check before ble_ll_rx_end).
 * Checked: the pushed frame against an independent RFC 3610 CCM written here on the software AES; loopback decrypt;
 * a flipped bit, a wrong packet counter, a wrong direction or a wrong key -> BLE_MBUF_HDR_F_MIC_FAILURE (NimBLE then
 * ends the link with 0x3D unless it is a retransmission); the header mask (SN / NESN / MD not authenticated); empty
 * PDUs neither encrypted nor checked; 27- and 251-byte payloads; encryption off; the T_IFS reply on an encrypted link
 * and a late one (BLE_PHY_ERR_TX_LATE, counted) with the 0xFFF2 timing; vendor command 0xFFF2.
 * Everything runs twice: on the Aes128 page (CCM in C, ccm_hw.c) and on the AesCcm page (aes_model.c with the CCM
 * engine on: the driver must take the whole-PDU path, soc_ccm_pdu), plus on both: the Core spec v5.4 Vol 6 Part C
 * section 1 sample packets LL_DATA1 (sent) / LL_DATA2 (received) byte for byte, the HCI_LE_Encrypt sample
 * SK = e(LTK, SKD) through ble_hw_encrypt_block, and a PDU after that ECB operation (one key cache for both paths).
 * Build and run: make enc-test OUT=<dir>. */
#include <stdio.h>
#include <stdlib.h>
#include "../ble/driver/src/ble_phy.c"
#include "aes_model.h"
#include "controller/ble_hw.h"

/* ---- stubs ---- */
#ifdef SOC_CORESTAT
struct soc_cs_radio g_soc_csr;
#endif
static uint8_t ll_state = BLE_LL_STATE_STANDBY;
struct ble_ll_conn_sm *g_ble_ll_conn_cur_sm;
static uint8_t pushed[260];                     /* the frame as pushed: header, length, payload (+ MIC) */
static unsigned npushed;
static uint8_t air[260];                        /* the frame the capture block holds */
static unsigned nair;
static uint32_t now_stamp = 1000;               /* SOC_TMR_NOW */
static uint32_t eof_stamp;
static int n_at;                                /* BLE_AT words written */
static uint32_t close_wr; static int n_close, rxc_armed;     /* the receive window: last CLOSE, writes of it */
static int bank257_on;                          /* the image's transmit bank: SOC_X_SYS_STATUS [1] */

uint8_t ble_ll_state_get(void) { return ll_state; }
uint32_t os_cputime_get32(void) { return 1000000; }
uint32_t soc_rd(uint32_t off)
{
    if (soc_aes_owns(off)) return soc_aes_rd(off);
    switch (off) {
    case SOC_CMD_SPACE: return 1;
    case SOC_X_SYS_STATUS: return SOC_X_SYS_ST_BLE_TXSCALE | (bank257_on ? SOC_X_SYS_ST_BLE_BANK257 : 0);
    case SOC_TMR_NOW: return now_stamp++ & STAMP_MASK;     /* time moves one stamp per read, so CCM takes time */
    case SOC_RXC_STATUS: if (rxc_armed) return 1;
        return (nair & 0xFFu) << 8 | (nair >> 8 & 1u) << 3 | 1u << 4 | 3;   /* the SoC's layout */
    case SOC_RXC_EOF: return eof_stamp;
    case SOC_RXC_SOF: return (eof_stamp - (nair + 3) * 8 * 60) & STAMP_MASK;
    case SOC_RXC_RSSI: return 100;
    default:
        if (off >= SOC_RXC_BUF && off < SOC_RXC_BUF + SOC_RXC_BUF_LEN) {
            uint32_t v = 0;
            for (unsigned j = 0; j < 4; j++) {
                unsigned i = off - SOC_RXC_BUF + j;
                v |= (uint32_t)(i < sizeof(air) ? air[i] : 0) << (8 * j);
            }
            return v;
        }
        return 0;
    }
}
void soc_wr(uint32_t off, uint32_t v)
{
    if (soc_aes_owns(off)) { soc_aes_wr(off, v); return; }
    if (off == SOC_RXC_CLOSE) { close_wr = v; n_close++; }
    if (off != SOC_CMD) return;
    switch (v >> 24) {
    case SOC_OP_BLE_PUSH3: for (int k = 0; k < 3; k++) pushed[npushed++] = (uint8_t)(v >> (8 * k)); break;
    case SOC_OP_BLE_PUSH1: pushed[npushed++] = (uint8_t)v; break;
    case SOC_OP_BLE_AT: n_at++; break;
    }
}
static int rx_end_calls;
static uint8_t got[260];
static struct ble_mbuf_hdr got_hdr;
int ble_ll_rx_start(uint8_t *rxbuf, uint8_t chan, struct ble_mbuf_hdr *hdr) { return 0; }
int ble_ll_rx_end(uint8_t *b, struct ble_mbuf_hdr *rxhdr)
{
    rx_end_calls++;
    memcpy(got, b, (size_t)b[1] + 2);
    got_hdr = *rxhdr;
    return 0;
}
void ble_ll_rx_early_end(uint8_t *rxbuf, struct ble_mbuf_hdr *rxhdr) {}
void ble_ll_wfr_timer_exp(void *arg) {}
#if MYNEWT_VAL(BLE_PHY_TX_STAGE)
/* the LL's side of the staging: what it would send next, and its PDU as an mbuf with its data in tx_pt[] */
static struct os_mbuf *next_m;
static uint8_t next_len, next_llid;
static uint64_t next_ctr;
uint8_t ble_ll_conn_tx_next(struct ble_ll_conn_sm *sm, struct os_mbuf **om, uint16_t *off, uint8_t *llid, uint64_t *ctr)
{
    *om = next_m; *off = 0; *llid = next_llid; *ctr = next_ctr;
    return next_m ? next_len : 0;
}
int os_mbuf_copydata(const struct os_mbuf *m, int off, int len, void *dst) { memcpy(dst, m->om_data + off, (size_t)len); return 0; }
uint8_t ble_ll_tx_mbuf_pducb(uint8_t *dptr, void *arg, uint8_t *hdr) { return 0; }    /* never called with staging */
#if MYNEWT_VAL(BLE_PHY_TX_STAGE) > 1
static uint32_t gen = 5;
uint32_t ble_ll_conn_tx_gen(void) { return gen; }
#endif
#endif
int hal_timer_set_cb(int t, struct hal_timer *tmr, hal_timer_cb cb, void *arg) { return 0; }
int hal_timer_start_at(struct hal_timer *tmr, uint32_t tick) { return 0; }
int hal_timer_stop(struct hal_timer *tmr) { return 0; }
uint32_t soc_irq_save(void) { return 0; }
void soc_irq_restore(uint32_t st) { (void)st; }
void soc_panic(const char *what, uint32_t a, uint32_t b) { printf("panic %s\n", what); exit(2); }

static int fails, checks;
#define CHECK(c, ...) do { checks++; if (!(c)) { fails++; printf("FAIL %s:%d: ", __FILE__, __LINE__); printf(__VA_ARGS__); printf("\n"); } } while (0)

/* ---- an independent BLE CCM (Core Vol 6 Part E; RFC 3610 M = 4, L = 2) on the software AES ---- */
static void ref_ccm(const uint8_t key[16], uint64_t ctr, int dir, const uint8_t iv[8], uint8_t hdr, const uint8_t *pt,
                    unsigned len, uint8_t *ct, uint8_t mic[4])
{
    struct aes128 a;
    uint8_t n[13], b[16], x[16], s[16];
    aes128_sw_init(&a, key);
    for (int i = 0; i < 5; i++) n[i] = (uint8_t)(ctr >> (8 * i));
    n[4] = (uint8_t)((n[4] & 0x7F) | (dir << 7));
    memcpy(n + 5, iv, 8);
    b[0] = 0x49; memcpy(b + 1, n, 13); b[14] = 0; b[15] = (uint8_t)len;
    aes128_sw_encrypt(&a, b, x);
    memset(b, 0, 16); b[0] = 0; b[1] = 1; b[2] = (uint8_t)(hdr & 0xE3);
    for (int i = 0; i < 16; i++) b[i] ^= x[i];
    aes128_sw_encrypt(&a, b, x);
    for (unsigned off = 0; off < len; off += 16) {
        for (unsigned i = 0; i < 16 && off + i < len; i++) x[i] ^= pt[off + i];
        aes128_sw_encrypt(&a, x, x);
    }
    for (unsigned i = 0, blk = 1; i < len; blk++) {
        b[0] = 1; memcpy(b + 1, n, 13); b[14] = 0; b[15] = (uint8_t)blk;
        aes128_sw_encrypt(&a, b, s);
        for (unsigned j = 0; j < 16 && i < len; j++, i++) ct[i] = pt[i] ^ s[j];
    }
    b[0] = 1; memcpy(b + 1, n, 13); b[14] = 0; b[15] = 0;
    aes128_sw_encrypt(&a, b, s);
    for (int i = 0; i < 4; i++) mic[i] = x[i] ^ s[i];
}

static const uint8_t SK[16] = {0x99, 0xAD, 0x1B, 0x52, 0x26, 0xA3, 0x7E, 0x3E, 0x05, 0x8E, 0x3B, 0x8E, 0x27, 0xC2, 0xC6, 0x66};
static const uint8_t IV[8] = {0x24, 0xAB, 0xDC, 0xBA, 0xBE, 0xBA, 0xAF, 0xDE};
static uint8_t p_key[16];                       /* staging(): the session key in force */
static uint8_t tx_hdr, tx_pt[251];
static unsigned tx_len;
static uint8_t pducb(uint8_t *dptr, void *arg, uint8_t *hdr) { *hdr = tx_hdr; memcpy(dptr, tx_pt, tx_len); return (uint8_t)tx_len; }

static void enc_on(const uint8_t *key, uint64_t ctr, int dir)
{
    ble_phy_encrypt_enable(key);
    ble_phy_encrypt_iv_set(IV);
    ble_phy_encrypt_header_mask_set(0xE3);     /* BLE_LL_PDU_HEADERMASK_DATA: SN, NESN, MD not authenticated */
    ble_phy_encrypt_counter_set(ctr, (uint8_t)dir);
}

/* transmit tx_pt[0..len) as a scheduled frame; the pushed bytes land in pushed[] */
static int tx(uint8_t hdr, unsigned len)
{
    tx_hdr = hdr; tx_len = len; npushed = 0;
    p.slot = 12; p.rf = 12;
    p.tx_at_valid = 1; p.tx_at = (now_stamp + 400 * 60) & STAMP_MASK;
    ble_phy_transition_set(BLE_PHY_TRANSITION_TO_RX, 150);
    return ble_phy_tx(pducb, NULL);
}

/* receive air[0..n) (header, length, payload, MIC) with a good CRC */
static void rx(const uint8_t *frame, unsigned n)
{
    memcpy(air, frame, n); nair = n;
    eof_stamp = now_stamp;
    p.state = BLE_PHY_STATE_RX;
    rx_end_calls = 0;
    ble_phy_isr_rx_hdr();
    ble_phy_isr_rx_end();
}

static int mic_failed(void) { return (got_hdr.rxinfo.flags & BLE_MBUF_HDR_F_MIC_FAILURE) != 0; }

static void roundtrip(unsigned len)
{
    uint8_t ct[251], mic[4], frame[260];
    for (unsigned i = 0; i < len; i++) tx_pt[i] = (uint8_t)(i * 7 + len);
    enc_on(SK, 0x1234567ull, 1);
    CHECK(tx(0x02 | 0x04 | 0x08 | 0x10, len) == 0, "tx %u", len);             /* LLID 2 with NESN, SN, MD set */
    ref_ccm(SK, 0x1234567ull, 1, IV, 0x1E, tx_pt, len, ct, mic);
    CHECK(npushed == len + 6 && pushed[1] == len + 4, "pushed %u bytes, length byte %u (payload %u)", npushed, pushed[1], len);
    CHECK(!memcmp(pushed + 2, ct, len) && !memcmp(pushed + 2 + len, mic, 4), "ciphertext + MIC match the reference (%u)", len);
    memcpy(frame, pushed, npushed);
    /* loopback: the peer's view (same counter and direction) */
    rx(frame, npushed);
    CHECK(rx_end_calls == 1 && !mic_failed() && got[1] == len && !memcmp(got + 2, tx_pt, len), "decrypt %u", len);
    /* SN / NESN / MD differ on air: not authenticated, still good */
    frame[0] ^= 0x1C;
    rx(frame, npushed);
    CHECK(!mic_failed() && !memcmp(got + 2, tx_pt, len), "header mask (%u)", len);
    frame[0] ^= 0x1C;
    /* LLID is authenticated */
    frame[0] ^= 0x03;
    rx(frame, npushed);
    CHECK(mic_failed(), "LLID change -> MIC failure (%u)", len);
    frame[0] ^= 0x03;
    /* a flipped payload bit and a flipped MIC bit */
    frame[2 + len / 2] ^= 0x10;
    uint32_t e0 = g_soc_phy_stats.rx_mic_err;
    rx(frame, npushed);
    CHECK(mic_failed() && g_soc_phy_stats.rx_mic_err == e0 + 1 && got[1] == len, "payload bit -> MIC failure (%u)", len);
    frame[2 + len / 2] ^= 0x10;
    frame[2 + len + 3] ^= 0x80;
    rx(frame, npushed);
    CHECK(mic_failed(), "MIC bit -> MIC failure (%u)", len);
    frame[2 + len + 3] ^= 0x80;
    /* wrong counter (a retransmission after the LL moved on), wrong direction, wrong key */
    ble_phy_encrypt_counter_set(0x1234568ull, 1);
    rx(frame, npushed);
    CHECK(mic_failed(), "counter + 1 -> MIC failure (%u)", len);
    ble_phy_encrypt_counter_set(0x1234567ull, 0);
    rx(frame, npushed);
    CHECK(mic_failed(), "other direction -> MIC failure (%u)", len);
    uint8_t k2[16];
    memcpy(k2, SK, 16); k2[0] ^= 1;
    enc_on(k2, 0x1234567ull, 1);
    rx(frame, npushed);
    CHECK(mic_failed(), "other key -> MIC failure (%u)", len);
    enc_on(SK, 0x1234567ull, 1);
    rx(frame, npushed);
    CHECK(!mic_failed() && !memcmp(got + 2, tx_pt, len), "right key again (%u)", len);
}

static int tx_reply(void)
{
    tx_hdr = 0x02; tx_len = 27; npushed = 0;
    return ble_phy_tx(pducb, NULL) == 0;
}

/* Core spec v5.4 Vol 6 Part C section 1: SK (the CCM section's byte string), IV, LL_DATA1 / LL_DATA2 */
static const uint8_t LTK_AES[16] = {0x4C, 0x68, 0x38, 0x41, 0x39, 0xF5, 0x74, 0xD8, 0x36, 0xBC, 0xF3, 0x4E, 0x9D, 0xFB, 0x01, 0xBF};
static const uint8_t SKD_AES[16] = {0x02, 0x13, 0x24, 0x35, 0x46, 0x57, 0x68, 0x79, 0xAC, 0xBD, 0xCE, 0xDF, 0xE0, 0xF1, 0x02, 0x13};
static const uint8_t DATA1_PT[29] = {0x0e, 0x1b, 0x17, 0x00, 0x63, 0x64, 0x65, 0x66, 0x67, 0x68, 0x69, 0x6a, 0x6b, 0x6c, 0x6d,
    0x6e, 0x6f, 0x70, 0x71, 0x31, 0x32, 0x33, 0x34, 0x35, 0x36, 0x37, 0x38, 0x39, 0x30};
static const uint8_t DATA1_CT[33] = {0x0e, 0x1f, 0x7a, 0x70, 0xd6, 0x64, 0x15, 0x22, 0x6d, 0xf2, 0x6b, 0x17, 0x83, 0x9a, 0x06,
    0x04, 0x05, 0x59, 0x6b, 0xd6, 0x56, 0x4f, 0x79, 0x6b, 0x5b, 0x9c, 0xe6, 0xff, 0x32, 0xf7, 0x5a, 0x6d, 0x33};
static const uint8_t DATA2_PT[29] = {0x06, 0x1b, 0x17, 0x00, 0x37, 0x36, 0x35, 0x34, 0x33, 0x32, 0x31, 0x30, 0x41, 0x42, 0x43,
    0x44, 0x45, 0x46, 0x47, 0x48, 0x49, 0x4a, 0x4b, 0x4c, 0x4d, 0x4e, 0x4f, 0x50, 0x51};
static const uint8_t DATA2_CT[33] = {0x06, 0x1f, 0xf3, 0x88, 0x81, 0xe7, 0xbd, 0x94, 0xc9, 0xc3, 0x69, 0xb9, 0xa6, 0x68, 0x46,
    0xdd, 0x47, 0x86, 0xaa, 0x8c, 0x39, 0xce, 0x54, 0x0d, 0x0d, 0xae, 0x3a, 0xdc, 0xdf, 0x89, 0xb9, 0x60, 0x88};

static void spec_vectors(void)
{
    struct ble_encryption_block ecb;
    memcpy(ecb.key, LTK_AES, 16);
    memcpy(ecb.plain_text, SKD_AES, 16);
    CHECK(ble_hw_encrypt_block(&ecb) == 0 && !memcmp(ecb.cipher_text, SK, 16), "HCI_LE_Encrypt sample: SK = e(LTK, SKD)");
    /* LL_DATA1: master -> slave, packetCounter 1, directionBit 1 */
    enc_on(SK, 1, 1);
    memcpy(tx_pt, DATA1_PT + 2, 27);
    CHECK(tx(DATA1_PT[0], 27) == 0 && npushed == 33 && !memcmp(pushed, DATA1_CT, 33), "LL_DATA1 encrypted as the spec");
    /* LL_DATA2: slave -> master, packetCounter 1, directionBit 0, received */
    enc_on(SK, 1, 0);
    rx(DATA2_CT, 33);
    CHECK(rx_end_calls == 1 && !mic_failed() && !memcmp(got, DATA2_PT, 29), "LL_DATA2 decrypted as the spec");
    /* an ECB operation under another key between two PDUs, then the PDU path again */
    memcpy(ecb.key, SKD_AES, 16);
    CHECK(ble_hw_encrypt_block(&ecb) == 0, "ECB under another key");
    enc_on(SK, 1, 1);
    CHECK(tx(DATA1_PT[0], 27) == 0 && !memcmp(pushed, DATA1_CT, 33), "LL_DATA1 again after the ECB (key reloaded)");
}

static uint32_t stat32(unsigned off)
{
    uint8_t out[SOC_PHYSTAT_LEN], nout = 0;
    uint32_t v;
    soc_phystat_vs_cmd(NULL, 0, out, &nout);
    memcpy(&v, out + off, 4);
    return v;
}
#define ENC_DEFER 99                            /* reply offsets of the encryption counters (soc_phystat.h) */
#define ENC_REUSE 103

/* data length, resent PDUs and late encryption without the engine (ble_phy.c "CCM without AesCcm's engine") */
static void ccm_limits(void)
{
    uint8_t first[260], again[260];
    unsigned n;
    CHECK(ble_phy_max_data_pdu_pyld() == (p.ccm_eng ? 250 : 128), "supported data length %u", ble_phy_max_data_pdu_pyld());

    /* a resent PDU (same LLID, payload and counter; SN / NESN / MD may differ) reuses the ciphertext on the C path */
    for (unsigned i = 0; i < 200; i++) tx_pt[i] = (uint8_t)(i * 13 + 5);
    enc_on(SK, 77, 1);
    uint32_t r0 = stat32(ENC_REUSE);
    CHECK(tx(0x02, 200) == 0, "first send");
    memcpy(first, pushed, n = npushed);
    CHECK(tx(0x02 | 0x1C, 200) == 0 && npushed == n && !memcmp(pushed + 2, first + 2, n - 2), "resend: same ciphertext");
    CHECK(stat32(ENC_REUSE) == r0 + (p.ccm_eng ? 0 : 1), "resend: ciphertext reused on the C path only (%u)",
          stat32(ENC_REUSE) - r0);
    ble_phy_encrypt_counter_set(78, 1);
    CHECK(tx(0x02, 200) == 0 && memcmp(pushed + 2, first + 2, n - 2), "next counter: a new ciphertext");
    memcpy(again, pushed, npushed);
    ble_phy_encrypt_counter_set(78, 1);
    tx_pt[199] ^= 1;
    CHECK(tx(0x02, 200) == 0 && memcmp(pushed + 2, again + 2, 200), "other payload, same counter: computed again");
    tx_pt[199] ^= 1;
    CHECK(tx(0x03, 200) == 0 && memcmp(pushed + 2, again + 2, n - 2), "other LLID: computed again");
    enc_on(SK, 78, 1);
    uint32_t r1 = stat32(ENC_REUSE);
    CHECK(tx(0x02, 200) == 0 && !memcmp(pushed + 2, again + 2, n - 2) && stat32(ENC_REUSE) == r1,
          "new key (same value): computed again, same result");
    uint8_t frame[260];
    memcpy(frame, pushed, npushed);
    rx(frame, npushed);
    CHECK(!mic_failed() && !memcmp(got + 2, tx_pt, 200), "reused / recomputed ciphertext decrypts");

    /* the LL's question before a new PDU (BLE_PHY_ENC_TX_FIT): fits before the T_IFS reply's arm time? */
    uint32_t d0 = stat32(ENC_DEFER);
    rx(frame, npushed);
    p.tx_at_valid = 0;
    /* left: 114, 84 and 14.5 us. Needed: the measured CCM time + 10 % (251 bytes: 84.4 us in C, 29.2 with the engine), plus
     * what the build adds for copy and push (TX_FIT) */
    static const uint8_t at[] = {30, 60, 130}, lens[] = {27, 128, 250};
    unsigned held = 0;
    for (unsigned i = 0; i < 3; i++) {
        for (unsigned j = 0; j < 3; j++) {
            double ccm = p.ccm_eng ? 4.0 + 0.1 * lens[j] : 2.41 * (2 * ((lens[j] + 15) / 16) + 3);
            double need = 1.1 * ccm + SOC_TX_FIT_US + lens[j] * SOC_TX_FIT_OCT_NS / 1000.0, left = 144.47 - at[i];
            now_stamp = eof_stamp + at[i] * 60;
            int fit = ble_phy_enc_tx_fits(lens[j]);
            held += !fit;
            CHECK(fit == (need < left), "%u us after the EOF: %u bytes need %.1f of %.1f us, fits %d", at[i], lens[j], need, left, fit);
        }
    }
    CHECK(held >= 2 && stat32(ENC_DEFER) == d0 + held, "held-back PDUs counted (%u of %u)", stat32(ENC_DEFER) - d0, held);
    p.tx_at_valid = 1; p.tx_at = (now_stamp + 400 * 60) & STAMP_MASK;
    CHECK(ble_phy_enc_tx_fits(251), "a scheduled start 400 us away: 251 bytes fit");
    ble_phy_disable();
    CHECK(ble_phy_enc_tx_fits(251), "no transmit time known: fits (nothing to hold back for)");
}

#if MYNEWT_VAL(BLE_PHY_TX_STAGE)
static struct { struct os_mbuf m; struct os_mbuf_pkthdr ph; struct ble_mbuf_hdr h; uint8_t d[260]; } mb[2];

/* the LL sends mbuf k's n bytes under counter ctr; the frame must be this plaintext's, whatever was prepared */
static void send_mb(int k, uint8_t hdr, unsigned n, uint64_t ctr, int reused, const char *what)
{
    uint8_t ct[251], mic[4];
    struct os_mbuf *m = &mb[k].m;
    struct ble_mbuf_hdr *h = BLE_MBUF_HDR_PTR(m);
    uint32_t r = stat32(ENC_REUSE);
    unsigned runs = soc_aes_model_ccm_runs;
    h->txinfo.hdr_byte = hdr;
    h->txinfo.pyld_len = (uint8_t)n;
    h->txinfo.offset = 0;
    ble_phy_encrypt_counter_set(ctr, 1);
    npushed = 0;
    p.slot = 12; p.rf = 12;
    p.tx_at_valid = 1; p.tx_at = (now_stamp + 400 * 60) & STAMP_MASK;
    CHECK(ble_phy_tx(ble_ll_tx_mbuf_pducb, m) == 0, "%s: sent", what);
    ble_phy_disable();
    ref_ccm(p_key, ctr, 1, p.iv, hdr, m->om_data, n, ct, mic);
    CHECK(npushed == n + 6 && pushed[0] == hdr && pushed[1] == n + 4 && !memcmp(pushed + 2, ct, n) &&
          !memcmp(pushed + 2 + n, mic, 4), "%s: this plaintext under counter %u", what, (unsigned)ctr);
    CHECK(stat32(ENC_REUSE) - r == (uint32_t)reused, "%s: %s", what, reused ? "prepared ciphertext used" : "encrypted now");
    CHECK(!p.ccm_eng || (soc_aes_model_ccm_runs - runs == !reused), "%s: engine runs %u", what, soc_aes_model_ccm_runs - runs);
}

static void prepare(struct ble_ll_conn_sm *sm, int task, int k, uint8_t llid, unsigned n, uint64_t ctr)
{
    next_m = &mb[k].m; next_llid = llid; next_len = (uint8_t)n; next_ctr = ctr;
    if (task) ble_phy_tx_stage(sm); else stage_next(sm);
}

/* PDUs prepared ahead: used for exactly the PDU, counter, key and IV they were made for, never for another one */
static void staging(void)
{
    static struct ble_ll_conn_sm sm;
    for (int k = 0; k < 2; k++) {
        mb[k].m.om_data = mb[k].d;
        for (unsigned i = 0; i < sizeof(mb[k].d); i++) mb[k].d[i] = (uint8_t)(i * 7 + 31 * k + 1);
    }
    sm.conn_role = BLE_LL_CONN_ROLE_CENTRAL;
    sm.flags.encrypted = 1;
    memcpy(sm.enc_data.enc_block.cipher_text, SK, 16);
    memcpy(sm.enc_data.iv, IV, 8);
    for (int task = 0; task < 2; task++) {
        enc_on(SK, 0, 1);
        memcpy(p_key, SK, 16);
        uint64_t c = 1000 + 100 * (unsigned)task;
        prepare(&sm, task, 0, 2, 247, c);
        send_mb(0, 0x02, 247, c, 1, "as predicted");
        send_mb(0, 0x02 | 0x1C, 247, c, 1, "resent with other SN, NESN, MD");
        prepare(&sm, task, 1, 2, 100, c + 1);
        send_mb(0, 0x02, 247, c, 1, "resent although the next one is prepared");
        send_mb(1, 0x02, 100, c + 1, 1, "then the next one");
        prepare(&sm, task, 0, 2, 200, c + 2);
        send_mb(1, 0x03, 30, c + 2, 0, "a control PDU took the counter");
        send_mb(0, 0x02, 200, c + 3, 0, "the prepared PDU under the counter after it");
        prepare(&sm, task, 1, 2, 200, c + 4);
        send_mb(1, 0x02, 150, c + 4, 0, "the length changed");
        prepare(&sm, task, 1, 2, 200, c + 5);
        send_mb(1, 0x01, 200, c + 5, 0, "the LLID changed");
        prepare(&sm, task, 0, 2, 200, c + 6);
        uint8_t iv2[8] = {9, 8, 7, 6, 5, 4, 3, 2}, k2[16] = {1, 2, 3};
        ble_phy_encrypt_iv_set(iv2);
        send_mb(0, 0x02, 200, c + 6, 0, "a new IV");
        prepare(&sm, 0, 1, 2, 200, c + 7);
        ble_phy_encrypt_enable(k2);
        memcpy(p_key, k2, 16);
        send_mb(1, 0x02, 200, c + 7, 0, "a new key");
    }
    next_m = NULL;
}
#endif

#if MYNEWT_VAL(BLE_PHY_TX_STAGE) > 1
static void send_plain(int k, uint8_t hdr, unsigned n, int reused, const char *what)
{
    struct ble_mbuf_hdr *h = BLE_MBUF_HDR_PTR(&mb[k].m);
    uint32_t r = stat32(ENC_REUSE);
    h->txinfo.hdr_byte = hdr;
    h->txinfo.pyld_len = (uint8_t)n;
    h->txinfo.offset = 0;
    npushed = 0;
    p.slot = 12; p.rf = 12;
    p.tx_at_valid = 1; p.tx_at = (now_stamp + 400 * 60) & STAMP_MASK;
    CHECK(ble_phy_tx(ble_ll_tx_mbuf_pducb, &mb[k].m) == 0, "%s: sent", what);
    ble_phy_disable();
    CHECK(npushed == n + 2 && pushed[0] == hdr && pushed[1] == n && !memcmp(pushed + 2, mb[k].d, n), "%s: this PDU as it is now", what);
    CHECK(stat32(ENC_REUSE) - r == (uint32_t)reused, "%s: %s", what, reused ? "prepared copy used" : "copied now");
}

/* links without encryption: a prepared copy is used only while the LL's number stands (no mbuf was given back) */
static void staging_plain(void)
{
    static struct ble_ll_conn_sm sm;
    g_ble_ll_conn_cur_sm = &sm;
    sm.conn_role = BLE_LL_CONN_ROLE_CENTRAL;
    ble_phy_encrypt_disable();
    for (int task = 0; task < 2; task++) {
        prepare(&sm, task, 0, 2, 251, gen);
        send_plain(0, 0x02, 251, 1, "plain, as predicted");
        send_plain(0, 0x1E, 251, 1, "plain, resent");
        prepare(&sm, task, 1, 2, 100, gen + 1);
        send_plain(0, 0x02, 251, 1, "plain, resent although the next is prepared");
        gen++;
        send_plain(1, 0x02, 100, 1, "plain, then the next");
        prepare(&sm, task, 1, 2, 90, gen + 1);
        gen += 2;                               /* the connection ended, the buffer has other data now */
        mb[1].d[5] ^= 0x55;
        send_plain(1, 0x02, 90, 0, "plain, the buffer was given back");
        gen++;
        prepare(&sm, task, 0, 2, 80, gen);
        send_plain(0, 0x02, 70, 0, "plain, the length changed");
        enc_on(SK, gen, 1);                     /* the number and a packet counter alike: still not the same PDU */
        memcpy(p_key, SK, 16);
        prepare(&sm, task, 0, 2, 60, gen);
        send_mb(0, 0x02, 60, gen, 0, "prepared without encryption, now encrypted");
        ble_phy_encrypt_disable();
        gen++;
    }
    next_m = NULL;
    g_ble_ll_conn_cur_sm = NULL;
}
#endif

#if MYNEWT_VAL(BLE_PHY_ENC_TX_FIT) > 1
/* PLAIN_FIT: a link without encryption asks too; held back unprepared, sent once prepared, and told apart from a prepared
 * PDU of another number */
static void plain_fit(void)
{
    static struct ble_ll_conn_sm sm;
    int32_t push = (SOC_STAGE_FIT_US + 251 * SOC_STAGE_FIT_OCT_NS / 1000) * US;
    int32_t all = SOC_TX_FIT_US * US + 251 * SOC_TX_FIT_OCT_NS * US / 1000;
    if (all <= push + 20) {
        return;                                 /* this build's TX_FIT expects no copy to be dearer than the push */
    }
    g_ble_ll_conn_cur_sm = &sm;
    sm.conn_role = BLE_LL_CONN_ROLE_CENTRAL;
    ble_phy_encrypt_disable();
#define FITS(left, len) (p.tx_at_valid = 1, p.tx_at = (now_stamp + (left)) & STAMP_MASK, ble_phy_enc_tx_fits(len))
    CHECK(FITS(all + 20, 251), "time for all of it: goes unprepared");
    CHECK(!FITS(all - 20, 251) && !FITS(all - 20, 251) && plain_run == 2, "not prepared: held back, %u in a row", plain_run);
    prepare(&sm, 0, 0, 2, 251, gen);
    STAILQ_FIRST(&sm.conn_txq) = OS_MBUF_PKTHDR(next_m ? next_m : &mb[0].m);
    CHECK(FITS(push + 20, 251) && plain_run == 0, "prepared: the push fits");
    CHECK(!FITS(push - 20, 251), "prepared, but not even the push fits: held back, not late for ever");
    CHECK(!FITS(push + 20, 250), "another length is not the prepared PDU");
    gen++;
    CHECK(!FITS(push + 20, 251), "nor is one under another number");
    STAILQ_INIT(&sm.conn_txq);
    p.tx_at_valid = 0;
    next_m = NULL;
    g_ble_ll_conn_cur_sm = NULL;
    ble_phy_disable();
}
#endif

/* CLOSE is an equality in the gateware: one already past when it is armed must be moved ahead of the clock */
static void late_window(void)
{
    int8_t slot = p.slot;
    p.slot = 3; rxc_armed = 1; n_close = 0;
    rx_arm(1, now_stamp + 100, now_stamp + 5000);
    CHECK(n_close == 1, "a window still ahead is left alone (%d writes)", n_close);
    n_close = 0;
    rx_arm(1, now_stamp - 9000, now_stamp - 4000);
    int32_t ahead = (int32_t)((close_wr - now_stamp) << 8) >> 8;
    CHECK(n_close == 2 && ahead > 0 && ahead <= 2 * 60, "a window already past ends now (%d writes, %d stamps ahead)", n_close, (int)ahead);
    n_close = 0;
    rx_arm(0, now_stamp - 9000, now_stamp - 4000);
    CHECK(n_close == 1, "no window: CLOSE plays no part");
    p.slot = slot; rxc_armed = 0;
    ble_phy_disable();
}

static void suite(void)
{
    ble_phy_init();
    late_window();
    spec_vectors();
    roundtrip(1);
    roundtrip(27);
    roundtrip(183);                             /* a 176-byte application payload + ATT 3 + L2CAP 4 */
    roundtrip(251);

    /* empty PDUs: never encrypted (no MIC), never checked */
    enc_on(SK, 9, 1);
    CHECK(tx(0x01, 0) == 0 && npushed == 2 && pushed[1] == 0, "empty PDU sent as is (%u bytes)", npushed);
    uint8_t empty[2] = {0x05, 0};
    rx(empty, 2);
    CHECK(rx_end_calls == 1 && !mic_failed() && got[1] == 0, "empty PDU received, no MIC check");
    /* a frame too short to hold a MIC on an encrypted link is not decrypted (NimBLE drops it by length) */
    uint8_t shortf[6] = {0x02, 4, 1, 2, 3, 4};
    rx(shortf, 6);
    CHECK(!mic_failed() && got[1] == 4, "4-byte frame: not decrypted, length kept");

    /* encryption off: plaintext both ways */
    ble_phy_encrypt_disable();
    for (unsigned i = 0; i < 10; i++) tx_pt[i] = (uint8_t)i;
    CHECK(tx(0x02, 10) == 0 && pushed[1] == 10 && !memcmp(pushed + 2, tx_pt, 10), "plaintext when off");
    rx(pushed, 12);
    CHECK(!mic_failed() && got[1] == 10 && !memcmp(got + 2, tx_pt, 10), "plaintext received when off");

    /* T_IFS reply on an encrypted link: armed from the received EOF, counted in 0xFFF2 */
    uint8_t out[SOC_PHYSTAT_LEN], nout = 0;
    CHECK(soc_phystat_vs_cmd((const uint8_t *)"\x01", 1, out, &nout) == 0 && nout == SOC_PHYSTAT_LEN, "phystat clear");
    enc_on(SK, 3, 0);
    for (unsigned i = 0; i < 27; i++) tx_pt[i] = (uint8_t)(0xA0 + i);
    CHECK(tx(0x02, 27) == 0, "a frame for the peer");
    uint8_t frame[64];
    memcpy(frame, pushed, npushed);
    unsigned nf = npushed;
    enc_on(SK, 3, 0);                           /* the peer's frame back (same counter / direction: the test is the PHY) */
    now_stamp = 2000000;
    rx(frame, nf);
    CHECK(!mic_failed(), "reply source decrypts");
    now_stamp = eof_stamp + 30 * 60;           /* 30 us of LL work after the EOF */
    int at0 = n_at;
    ble_phy_transition_set(BLE_PHY_TRANSITION_TO_TX, 150);
    p.tx_at_valid = 0;
    CHECK(tx_reply(), "T_IFS reply accepted");
    CHECK(n_at == at0 + 1, "T_IFS reply armed");
    CHECK(soc_phystat_vs_cmd(NULL, 0, out, &nout) == 0 && nout == SOC_PHYSTAT_LEN && out[0] == SOC_PHYSTAT_FORMAT, "phystat read");
    uint32_t ifs_n, ifs_enc_n, late;
    uint16_t min_lead_enc, used_enc, dec_len, enc_len;
    memcpy(&ifs_n, out + 25, 4); memcpy(&ifs_enc_n, out + 29, 4); memcpy(&late, out + 33, 4);
    memcpy(&min_lead_enc, out + 39, 2); memcpy(&used_enc, out + 41, 2); memcpy(&dec_len, out + 45, 2);
    memcpy(&enc_len, out + 49, 2);
    CHECK(ifs_n == 1 && ifs_enc_n == 1 && late == 0, "ifs counts %u %u %u", ifs_n, ifs_enc_n, late);
    CHECK(used_enc >= 30 * 60 && used_enc < 30 * 60 + 60 &&
          min_lead_enc <= 150 * 60 - SOC_IFS_PORT_LAT - SOC_RADIO_EXTRA - 30 * 60 &&
          min_lead_enc > 150 * 60 - SOC_IFS_PORT_LAT - SOC_RADIO_EXTRA - 30 * 60 - 60,
          "EOF -> BLE_AT %u stamps, lead %u stamps", used_enc, min_lead_enc);
    CHECK(dec_len == 27 && enc_len == 27, "CCM lengths %u %u", dec_len, enc_len);
    /* the same reply, too late: refused and counted */
    rx(frame, nf);
    now_stamp = eof_stamp + 149 * 60;
    ble_phy_transition_set(BLE_PHY_TRANSITION_TO_TX, 150);
    p.tx_at_valid = 0;
    tx_hdr = 0x02; tx_len = 27; npushed = 0;
    CHECK(ble_phy_tx(pducb, NULL) == BLE_PHY_ERR_TX_LATE, "late T_IFS reply refused");
    soc_phystat_vs_cmd(NULL, 0, out, &nout);
    memcpy(&late, out + 33, 4);
    CHECK(late == 1, "late encrypted reply counted (%u)", late);
    CHECK(soc_phystat_vs_cmd((const uint8_t *)"\x02", 1, out, &nout) == 0x12, "phystat bad parameter");
    ccm_limits();
#if MYNEWT_VAL(BLE_PHY_TX_STAGE)
    staging();
#endif
#if MYNEWT_VAL(BLE_PHY_TX_STAGE) > 1
    staging_plain();
#endif
#if MYNEWT_VAL(BLE_PHY_ENC_TX_FIT) > 1
    plain_fit();
#endif
    /* the transmit bank: 250 octets and the discard after a refused arm on an old image, 251 and none on a fixed one */
    if (soc_ccm_engine()) {
        for (bank257_on = 0; bank257_on < 2; bank257_on++) {
            CHECK(ble_phy_max_data_pdu_pyld() == 250 + bank257_on, "bank %d: %u octets", bank257_on, ble_phy_max_data_pdu_pyld());
            int at = n_at;
            p.tx_dirty = 1;
            CHECK(tx(0x02, 20) == 0 && n_at - at == (bank257_on ? 1 : 2), "bank %d: %d arms", bank257_on, n_at - at);
        }
        bank257_on = 0;
        ble_phy_disable();
    }
}

int main(void)
{
    soc_aes_model_ccm(0);                       /* Aes128 page: CCM in C (ccm_hw.c) */
    suite();
    CHECK(!p.ccm_eng && soc_aes_model_ccm_runs == 0, "Aes128 page: C path (engine %u, runs %u)", p.ccm_eng, soc_aes_model_ccm_runs);
    int c0 = checks, f0 = fails;
    printf("enc_test (Aes128, CCM in C): %d checks, %d failed\n", c0, f0);
    soc_aes_model_ccm(1);                       /* AesCcm page: the whole-PDU engine (soc_ccm_pdu) */
    suite();
    CHECK(p.ccm_eng && soc_aes_model_ccm_runs > 20, "AesCcm page: engine path (engine %u, runs %u)", p.ccm_eng, soc_aes_model_ccm_runs);
    printf("enc_test (AesCcm, CCM engine): %d checks, %d failed\n", checks - c0, fails - f0);
    printf("enc_test: %d checks, %d failed\n", checks, fails);
    return fails != 0;
}
