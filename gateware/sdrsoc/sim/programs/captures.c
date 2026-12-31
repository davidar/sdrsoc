/* SPDX-License-Identifier: MIT */
/* A radio with two captures besides the BLE one (tests/test_soc.py: "aux", 2 positions, and "small", 1 position and 8 bytes), each
   hearing its own frame while the BLE capture hears another. Mailbox packets:
   'N' count info1 info2 info3          what the SoC says it has (capture 3 is not there)
   'B' status buf[0..11]                the BLE capture, position 12
   'C' status sof eof rssi buf[0..11] pend_before pend_armed    capture 1, position 1, taken on its interrupt bit
   'D' status buf[0..7] dropped         capture 2: a frame longer than its buffer, then the count of the one it was not armed for */
#include "soc.h"

static void put_words(char tag, const uint32_t *v, int n) {
    mbx_put((uint8_t)tag);
    for (int k = 0; k < n; k++) mbx_put32(v[k]);
    mbx_eop();
}

void trap_handler(uint32_t cause) { (void)cause; }

int main(void) {
    uint32_t v[10];
    v[0] = SOC_REG(SOC_X_SYS_CAPTURES);
    for (unsigned k = 1; k <= 3; k++) v[k] = SOC_REG(SOC_X_CAP(k, SOC_X_CAP_INFO));
    put_words('N', v, 4);
    SOC_REG(SOC_RXC_CTRL) = 1 | (12u << 8);
    SOC_REG(SOC_RXC_ARM) = 1;
    SOC_REG(SOC_X_CAP(1, SOC_X_CAP_CTRL)) = 1 | (1u << 8);
    SOC_REG(SOC_X_CAP(1, SOC_X_CAP_ARM)) = 1;
    SOC_REG(SOC_X_CAP(2, SOC_X_CAP_CTRL)) = 0;            /* not enabled: hears nothing, counts nothing, does not interrupt */
    while (!(SOC_REG(SOC_IRQ_PEND) & SOC_X_IRQ_CAP)) ;
    v[0] = SOC_REG(SOC_X_CAP(1, SOC_X_CAP_STATUS)); v[1] = SOC_REG(SOC_X_CAP(1, SOC_X_CAP_SOF)); v[2] = SOC_REG(SOC_X_CAP(1, SOC_X_CAP_EOF));
    v[3] = SOC_REG(SOC_X_CAP(1, SOC_X_CAP_RSSI));
    for (unsigned k = 0; k < 3; k++) v[4 + k] = SOC_REG(SOC_X_CAP(1, SOC_X_CAP_BUF) + 4 * k);
    v[7] = SOC_REG(SOC_IRQ_PEND);
    SOC_REG(SOC_X_CAP(1, SOC_X_CAP_ARM)) = 2;
    v[8] = SOC_REG(SOC_IRQ_PEND);
    put_words('C', v, 9);
    while (!(SOC_REG(SOC_IRQ_PEND) & SOC_IRQ_RX_END)) ;
    v[0] = SOC_REG(SOC_RXC_STATUS);
    for (unsigned k = 0; k < 3; k++) v[1 + k] = SOC_REG(SOC_RXC_BUF + 4 * k);
    put_words('B', v, 4);
    SOC_REG(SOC_X_CAP(2, SOC_X_CAP_CTRL)) = 1;
    SOC_REG(SOC_X_CAP(2, SOC_X_CAP_ARM)) = 1;
    while ((SOC_REG(SOC_X_CAP(2, SOC_X_CAP_STATUS)) & 3) != 3) ;
    v[0] = SOC_REG(SOC_X_CAP(2, SOC_X_CAP_STATUS));
    v[1] = SOC_REG(SOC_X_CAP(2, SOC_X_CAP_BUF)); v[2] = SOC_REG(SOC_X_CAP(2, SOC_X_CAP_BUF) + 4);
    while (!(SOC_REG(SOC_X_CAP(2, SOC_X_CAP_STATUS)) >> 16)) ;       /* the next frame finds it done: dropped */
    v[3] = SOC_REG(SOC_X_CAP(2, SOC_X_CAP_STATUS));
    v[4] = SOC_REG(SOC_X_CAP(2, SOC_X_CAP_BUF) + 8);                 /* past its 8 bytes: another capture's would be a fault */
    put_words('D', v, 5);
    for (;;) __asm__ volatile ("wfi");
}
