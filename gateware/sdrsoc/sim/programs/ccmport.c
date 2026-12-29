/* SPDX-License-Identifier: MIT */
/* The NimBLE port's whole-PDU CCM path (the firmware's ble/driver/src/ccm_hw.c soc_ccm_pdu / soc_ccm_engine, the code
 * ble_phy.c runs on an AesCcm image) linked here unchanged and run on VexRiscv with Soc(aes="aesccm") in the
 * Verilator Soc bench (tests/test_soc.py test_port_ccm_engine_spec_vectors_both_ways).
 * Packets:
 *   'P' engine (u8: soc_ccm_engine())
 *   'K' SK (16 bytes) = aes128_encrypt(LTK, SKD) through the port's ECB path (the spec's HCI_LE_Encrypt sample)
 *   'R' kind (u8: 0 encrypt, 1 decrypt), counter (u8), dir (u8), X_SYS_CYCLE clocks of the soc_ccm_pdu call (u32),
 *       CCM_STATUS (u32), PDU bytes after the call (header, length, payload [, MIC])
 * Encrypted here: the spec's LL_DATA1 (counter 1, direction 1), then a pattern payload (bytes k * 7 + len, header
 * 0x02, counter 5, direction 1) of 27 / 183 / 251 bytes, twice each (the second call warm). Decrypted here: every
 * host message (SOC_RX bytes ending in EOP): counter (u8), dir (u8), PDU (header, length, ciphertext, MIC); a
 * message of one byte 0xFF ends the run ("done"). Key SK, IV and header mask 0xE3 throughout (Core spec v5.4 Vol 6
 * Part C section 1). */
#include <stddef.h>
#include "soc.h"
#include "aes128.h"
#include "ble_ccm.h"

uint32_t soc_irq_save(void) { uint32_t s = csr_read(mstatus) & 8u; csr_clear(mstatus, 8u); return s; }
void soc_irq_restore(uint32_t s) { if (s) csr_set(mstatus, 8u); }
void soc_panic(const char *what, uint32_t a, uint32_t b) { (void)what; (void)a; (void)b; for (;;) { } }
void trap_handler(uint32_t cause) { (void)cause; }
void *memcpy(void *d, const void *s, size_t n) { uint8_t *x = d; const uint8_t *y = s; while (n--) *x++ = *y++; return d; }
void *memset(void *d, int v, size_t n) { uint8_t *x = d; while (n--) *x++ = (uint8_t)v; return d; }

static const uint8_t LTK_AES[16] = {0x4C, 0x68, 0x38, 0x41, 0x39, 0xF5, 0x74, 0xD8, 0x36, 0xBC, 0xF3, 0x4E, 0x9D, 0xFB, 0x01, 0xBF};
static const uint8_t SKD_AES[16] = {0x02, 0x13, 0x24, 0x35, 0x46, 0x57, 0x68, 0x79, 0xAC, 0xBD, 0xCE, 0xDF, 0xE0, 0xF1, 0x02, 0x13};
static const uint8_t IV[8] = {0x24, 0xAB, 0xDC, 0xBA, 0xBE, 0xBA, 0xAF, 0xDE};
static const uint8_t DATA1_PT[29] = {0x0e, 0x1b, 0x17, 0x00, 0x63, 0x64, 0x65, 0x66, 0x67, 0x68, 0x69, 0x6a, 0x6b, 0x6c, 0x6d,
    0x6e, 0x6f, 0x70, 0x71, 0x31, 0x32, 0x33, 0x34, 0x35, 0x36, 0x37, 0x38, 0x39, 0x30};
static uint32_t pdu[(2 + 251 + 4 + 3) / 4];    /* word aligned, whole words: what soc_ccm_pdu needs (ble_phy's txbuf) */
static const unsigned LENS[3] = {27, 183, 251};

static void report(unsigned kind, unsigned ctr, unsigned dir, uint32_t clocks, uint32_t st)
{
    const uint8_t *b = (const uint8_t *)pdu;
    mbx_put('R'); mbx_put((uint8_t)kind); mbx_put((uint8_t)ctr); mbx_put((uint8_t)dir);
    mbx_put32(clocks); mbx_put32(st);
    for (unsigned k = 0; k < 2u + b[1]; k++) mbx_put(b[k]);
    mbx_eop();
}

static uint32_t timed(const struct aes128 *sk, unsigned ctr, unsigned dir, int decrypt, uint32_t *st)
{
    uint32_t c0 = SOC_REG(SOC_X_SYS_CYCLE);
    *st = soc_ccm_pdu(sk, IV, ctr, (int)dir, 0xE3, (uint8_t *)pdu, decrypt);
    return SOC_REG(SOC_X_SYS_CYCLE) - c0;
}

int main(void)
{
    struct aes128 ltk, sk;
    uint8_t skb[16], *b = (uint8_t *)pdu;
    uint32_t st, clk;
    mbx_put('P'); mbx_put((uint8_t)soc_ccm_engine()); mbx_eop();
    aes128_init(&ltk, LTK_AES);
    aes128_encrypt(&ltk, SKD_AES, skb);
    mbx_put('K');
    for (int i = 0; i < 16; i++) mbx_put(skb[i]);
    mbx_eop();
    aes128_init(&sk, skb);
    memcpy(b, DATA1_PT, sizeof DATA1_PT);
    clk = timed(&sk, 1, 1, 0, &st);
    report(0, 1, 1, clk, st);
    for (int li = 0; li < 3; li++) {
        for (int rep = 0; rep < 2; rep++) {
            unsigned len = LENS[li];
            b[0] = 0x02; b[1] = (uint8_t)len;
            for (unsigned k = 0; k < len; k++) b[2 + k] = (uint8_t)(k * 7 + len);
            clk = timed(&sk, 5, 1, 0, &st);
            report(0, 5, 1, clk, st);
        }
    }
    for (;;) {                                   /* host messages: decrypt each */
        uint8_t msg[2 + 2 + 251 + 4];
        unsigned n = 0;
        for (;;) {
            uint32_t r = SOC_REG(SOC_MBX_RX);
            if (!(r & SOC_MBX_RX_VALID)) continue;
            if (n < sizeof msg) msg[n++] = (uint8_t)r;
            if (r & SOC_MBX_RX_EOP) break;
        }
        if (n == 1 && msg[0] == 0xFF) break;
        memcpy(b, msg + 2, n - 2);
        clk = timed(&sk, msg[0], msg[1], 1, &st);
        report(1, msg[0], msg[1], clk, st);
    }
    for (const char *h = "done"; *h; h++) mbx_put((uint8_t)*h);
    mbx_eop();
    for (;;) { __asm__ volatile ("wfi"); }
}
