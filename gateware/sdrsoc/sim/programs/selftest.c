/* SPDX-License-Identifier: MIT */
/* Peripheral self-test for the Soc bench (tests/test_soc.py; polled, no interrupts). Mailbox packets:
   'T' us sub now      timer latch (host checks now == 60 us + sub mod 2^24)
   'R' 8 bytes         RNG
   'P'                 after three SOC_CMD words: BLE_PUSH3, BLE_PUSH1, BLE_PUSH1 (host checks the spacing)
   'W' status pend     windowed capture with no frame in the window -> RX_WFR
   'X' status sof eof rssi pend buf[0..11]   free capture of the next frame on position 12
   'A' id status result[16]   AES block: FIPS-197 C.1 (key 00..0f, plaintext 00112233..ff) */
#include "soc.h"

static void put_words(char tag, const uint32_t *v, int n) {
    mbx_put((uint8_t)tag);
    for (int k = 0; k < n; k++) mbx_put32(v[k]);
    mbx_eop();
}

void trap_handler(uint32_t cause) { (void)cause; }

int main(void) {
    uint32_t v[8];
    v[0] = SOC_REG(SOC_TMR_US); v[1] = SOC_REG(SOC_TMR_SUB); v[2] = SOC_REG(SOC_TMR_NOW);
    put_words('T', v, 3);
    mbx_put('R');
    SOC_REG(SOC_RNG_DEC) = 0;   /* a bus test, not an entropy test: undecimated so the bytes come at once (reset is 6) */
    for (int k = 0; k < 8; k++) { uint32_t r; do r = SOC_REG(SOC_RNG); while (!(r >> 31)); mbx_put((uint8_t)r); }
    mbx_eop();
    SOC_REG(SOC_CMD) = (SOC_OP_BLE_PUSH3 << 24) | 0x030201;
    SOC_REG(SOC_CMD) = (SOC_OP_BLE_PUSH1 << 24) | 0x04;
    SOC_REG(SOC_CMD) = (SOC_OP_BLE_PUSH1 << 24) | 0x05;
    while (SOC_REG(SOC_CMD_SPACE) != 64) ;
    mbx_put('P'); mbx_eop();
    /* windowed, a window with no frame in it: [now + 600, now + 1200) stamps */
    uint32_t now = SOC_REG(SOC_X_SYS_NOW);
    SOC_REG(SOC_RXC_OPEN) = (now + 600) & 0xFFFFFF;
    SOC_REG(SOC_RXC_CLOSE) = (now + 1200) & 0xFFFFFF;
    SOC_REG(SOC_RXC_CTRL) = 1 | (12u << 8) | (1u << 16);
    SOC_REG(SOC_RXC_ARM) = 1;
    while (!(SOC_REG(SOC_IRQ_PEND) & SOC_IRQ_RX_WFR)) ;
    v[0] = SOC_REG(SOC_RXC_STATUS); v[1] = SOC_REG(SOC_IRQ_PEND);
    put_words('W', v, 2);
    SOC_REG(SOC_IRQ_ACK) = 0xFFFF;
    /* free mode: the next frame */
    SOC_REG(SOC_RXC_CTRL) = 1 | (12u << 8);
    SOC_REG(SOC_RXC_ARM) = 1;
    while (!(SOC_REG(SOC_IRQ_PEND) & SOC_IRQ_RX_END)) ;
    v[0] = SOC_REG(SOC_RXC_STATUS); v[1] = SOC_REG(SOC_RXC_SOF); v[2] = SOC_REG(SOC_RXC_EOF); v[3] = SOC_REG(SOC_RXC_RSSI);
    v[4] = SOC_REG(SOC_IRQ_PEND);
    v[5] = SOC_REG(SOC_RXC_BUF); v[6] = SOC_REG(SOC_RXC_BUF + 4); v[7] = SOC_REG(SOC_RXC_BUF + 8);
    put_words('X', v, 8);
    for (int k = 0; k < 4; k++) {
        SOC_REG(SOC_AES_KEY0 + 4 * k) = 0x03020100u + 0x04040404u * k;
        SOC_REG(SOC_AES_BLOCK0 + 4 * k) = 0x33221100u + 0x44444444u * k;
    }
    SOC_REG(SOC_AES_CTRL) = SOC_AES_CTRL_INIT | SOC_AES_CTRL_NEXT;
    uint32_t st;
    while (!((st = SOC_REG(SOC_AES_STATUS)) & SOC_AES_ST_VALID)) ;
    v[0] = SOC_REG(SOC_AES_ID); v[1] = st;
    for (int k = 0; k < 4; k++) v[2 + k] = SOC_REG(SOC_AES_RESULT0 + 4 * k);
    put_words('A', v, 6);
    for (;;) __asm__ volatile ("wfi");
}
