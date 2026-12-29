/* SPDX-License-Identifier: MIT */
/* A first program for the core:
   - sends "hello" as one mailbox packet at start;
   - counts 1 kHz timer interrupts (SOC_TMR_CMP, level-sensitive) and sends 't' + ticks (u32 LE) every
     `report_every` ticks (default 1000);
   - echoes every host packet back prefixed with 'e';
   - host packet 'r' lo hi: set report_every; 'c' + u32 LE: push that word into the radio's command bus (SOC_CMD),
     then answer 'c' + SOC_CMD_SPACE; 'a' + u32 LE delay: BLE_AT(now + delay) into SOC_CMD, answer 'a' + T;
   - 'k' pos: arm the RX capture (free mode) on BLE position pos; when the frame ends (SOC_IRQ_RX_END) send
     'k' + RXC_STATUS + RXC_SOF + RXC_EOF + RXC_RSSI (u32 LE each) + the captured bytes;
   - every BleTimedTx result (SOC_IRQ_TX_RES, the TX-result FIFO) is sent as 'x' + SOC_TXR_POP + SOC_TXR_T.
   Interrupts: machine timer, and the external line with SOC_IRQ_MBOX_RX enabled; the main loop sleeps in wfi. */
#include "soc.h"

#define TICK_US 1000u
static volatile uint32_t ticks;
static uint32_t report_every = 1000;

void trap_handler(uint32_t cause) {
    if (cause == MCAUSE_TIMER) {
        SOC_REG(SOC_TMR_CMP) += TICK_US;
        ticks++;
    } else if (cause == MCAUSE_EXT) {                  /* mailbox RX non-empty: main drains it */
        SOC_REG(SOC_IRQ_EN) &= ~(SOC_IRQ_MBOX_RX | SOC_IRQ_TX_RES | SOC_IRQ_RX_END);
    }
}

int main(void) {
    static uint8_t buf[300];
    uint32_t n = 0, reported = 0;
    for (const char *h = "hello"; *h; h++) mbx_put((uint8_t)*h);
    mbx_eop();
    SOC_REG(SOC_TMR_CMP) = SOC_REG(SOC_TMR_US) + TICK_US;
    SOC_REG(SOC_TMR_CMP_EN) = 1;
    SOC_REG(SOC_IRQ_EN) = SOC_IRQ_MBOX_RX | SOC_IRQ_TX_RES | SOC_IRQ_RX_END;
    csr_set(mie, (1u << 7) | (1u << 11));
    csr_set(mstatus, 1u << 3);
    for (;;) {
        __asm__ volatile ("wfi");
        uint32_t t = ticks;
        if (t - reported >= report_every) {
            reported = t;
            mbx_put('t'); mbx_put32(t); mbx_eop();
        }
        if (SOC_REG(SOC_IRQ_PEND) & SOC_IRQ_RX_END) {
            uint32_t st = SOC_REG(SOC_RXC_STATUS), nb = ((st >> 8) & 0xFF) | ((st >> 3) & 1) << 8;
            mbx_put('k'); mbx_put32(st); mbx_put32(SOC_REG(SOC_RXC_SOF)); mbx_put32(SOC_REG(SOC_RXC_EOF));
            mbx_put32(SOC_REG(SOC_RXC_RSSI));
            for (uint32_t k = 0; k < nb; k += 4) {
                uint32_t v = SOC_REG(SOC_RXC_BUF + k);
                for (uint32_t j = k; j < k + 4 && j < nb; j++, v >>= 8) mbx_put((uint8_t)v);
            }
            mbx_eop();
            SOC_REG(SOC_IRQ_ACK) = SOC_IRQ_RX_END | SOC_IRQ_RX_HDR;
        }
        for (;;) {
            uint32_t x = SOC_REG(SOC_TXR_POP);
            if (!(x >> 31)) break;
            mbx_put('x'); mbx_put32(x); mbx_put32(SOC_REG(SOC_TXR_T)); mbx_eop();
        }
        for (;;) {
            uint32_t r = SOC_REG(SOC_MBX_RX);
            if (!(r & SOC_MBX_RX_VALID)) break;
            if (n < sizeof buf) buf[n++] = (uint8_t)r;
            if (r & SOC_MBX_RX_EOP) {
                if (n >= 3 && buf[0] == 'r') report_every = buf[1] | (uint32_t)buf[2] << 8;
                if (n >= 5 && buf[0] == 'c') {
                    SOC_REG(SOC_CMD) = buf[1] | (uint32_t)buf[2] << 8 | (uint32_t)buf[3] << 16 | (uint32_t)buf[4] << 24;
                    mbx_put('c'); mbx_put32(SOC_REG(SOC_CMD_SPACE)); mbx_eop();
                }
                if (n >= 2 && buf[0] == 'k') {
                    SOC_REG(SOC_RXC_CTRL) = 1 | (uint32_t)(buf[1] & 31) << 8;
                    SOC_REG(SOC_RXC_ARM) = 1;
                    SOC_REG(SOC_IRQ_ACK) = SOC_IRQ_RX_END | SOC_IRQ_RX_HDR;
                }
                if (n >= 5 && buf[0] == 'a') {
                    uint32_t t = (SOC_REG(SOC_X_SYS_NOW) + (buf[1] | (uint32_t)buf[2] << 8 | (uint32_t)buf[3] << 16)) & 0xFFFFFF;
                    SOC_REG(SOC_CMD) = (SOC_OP_BLE_AT << 24) | t;
                    mbx_put('a'); mbx_put32(t); mbx_eop();
                }
                mbx_put('e');
                for (uint32_t k = 0; k < n; k++) mbx_put(buf[k]);
                mbx_eop();
                n = 0;
            }
        }
        SOC_REG(SOC_IRQ_EN) |= SOC_IRQ_MBOX_RX | SOC_IRQ_TX_RES | SOC_IRQ_RX_END;
    }
}
