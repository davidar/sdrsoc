/* SPDX-License-Identifier: MIT */
/* AES-CCM timing on the real core: the NimBLE port's src/ccm_hw.c (BLE CCM on the AES block,
   the firmware's AES=hw path), linked here unchanged and run on VexRiscv with the AES block, in the Verilator
   Soc bench (tests/test_soc.py test_ccm_hw_cycles_on_the_core). For each payload length: encrypt twice, then decrypt +
   MIC check twice (the first call of each pays the I-cache misses). One packet per call:
   'c', length (u8), kind (0 enc, 1 dec), X_SYS_CYCLE clocks (u32 LE), MIC (4 bytes), decrypt result (u8: 0 = MIC ok).
   The key and nonce are fixed (test_soc.py recomputes the MIC); the payload is bytes k * 7 + length. */
#include <stddef.h>
#include "soc.h"
#include "aes128.h"
#include "ble_ccm.h"

/* ccm_hw.c's machine hooks (the firmware's include/sdrsoc/arch.h) */
uint32_t soc_irq_save(void) { uint32_t s = csr_read(mstatus) & 8u; csr_clear(mstatus, 8u); return s; }
void soc_irq_restore(uint32_t s) { if (s) csr_set(mstatus, 8u); }
void soc_panic(const char *what, uint32_t a, uint32_t b) { (void)what; (void)a; (void)b; for (;;) { } }
void trap_handler(uint32_t cause) { (void)cause; }
void *memcpy(void *d, const void *s, size_t n) { uint8_t *x = d; const uint8_t *y = s; while (n--) *x++ = *y++; return d; }
void *memset(void *d, int v, size_t n) { uint8_t *x = d; while (n--) *x++ = (uint8_t)v; return d; }

static const uint8_t KEY[16] = {1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15, 16};
static const uint8_t IV[8] = {0xaa, 0xbb, 0xcc, 0xdd, 1, 2, 3, 4};
static uint8_t txbuf[2 + 251 + 4];             /* as in ble_phy.c: payload at offset 2 (unaligned for the block) */
static const unsigned LENS[3] = {27, 183, 251};

static void report(unsigned len, unsigned kind, uint32_t clocks, const uint8_t *mic, int r)
{
    mbx_put('c'); mbx_put((uint8_t)len); mbx_put((uint8_t)kind); mbx_put32(clocks);
    for (int i = 0; i < 4; i++) mbx_put(mic[i]);
    mbx_put((uint8_t)r); mbx_eop();
}

int main(void)
{
    struct aes128 aes;
    uint8_t nonce[13], mic[4];
    aes128_init(&aes, KEY);
    for (int li = 0; li < 3; li++) {
        unsigned len = LENS[li];
        for (int rep = 0; rep < 2; rep++) {
            for (unsigned k = 0; k < len; k++) txbuf[2 + k] = (uint8_t)(k * 7 + len);
            uint32_t c0 = SOC_REG(SOC_X_SYS_CYCLE);
            ble_ccm_nonce(nonce, 5, 1, IV);
            ble_ccm_encrypt(&aes, nonce, 0x02, &txbuf[2], len, &txbuf[2 + len]);
            uint32_t c1 = SOC_REG(SOC_X_SYS_CYCLE);
            for (int i = 0; i < 4; i++) mic[i] = txbuf[2 + len + i];
            report(len, 0, c1 - c0, mic, 0);
        }
        for (int rep = 0; rep < 2; rep++) {
            uint8_t enc[2 + 251 + 4];
            for (unsigned k = 0; k < len + 4; k++) enc[k] = txbuf[2 + k];
            uint32_t c0 = SOC_REG(SOC_X_SYS_CYCLE);
            ble_ccm_nonce(nonce, 5, 1, IV);
            int r = ble_ccm_decrypt(&aes, nonce, 0x02, &txbuf[2], len, &txbuf[2 + len]);
            uint32_t c1 = SOC_REG(SOC_X_SYS_CYCLE);
            report(len, 1, c1 - c0, mic, r);
            for (unsigned k = 0; k < len + 4; k++) txbuf[2 + k] = enc[k];    /* the ciphertext again */
        }
    }
    for (const char *h = "done"; *h; h++) mbx_put((uint8_t)*h);
    mbx_eop();
    for (;;) { __asm__ volatile ("wfi"); }
}
