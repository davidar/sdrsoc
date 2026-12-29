/* SPDX-License-Identifier: MIT */
/* Interrupt-latency probe: RX capture armed (free mode) on BLE position `slot` (from
   the host packet 's' n, default 12 = BLE 38); on SOC_IRQ_RX_END the handler does the least a T_IFS reply needs:
   read the EOF stamp, write BLE_AT(EOF + 9000 - 339) into SOC_CMD, acknowledge, re-arm. The test bench measures
   the clocks from the receiver's EOF to the BLE_AT word on the radio's command bus. Also reports, per frame,
   'l' + X_SYS_CYCLE at handler entry + at the BLE_AT write (u32 LE each) + RXC_STATUS. */
#include "soc.h"

static volatile uint32_t t_entry, t_cmd, st, pending;

void trap_handler(uint32_t cause) {
    if (cause == MCAUSE_EXT) {
        uint32_t c0 = SOC_REG(SOC_X_SYS_CYCLE);
        uint32_t eof = SOC_REG(SOC_RXC_EOF);
        SOC_REG(SOC_CMD) = (SOC_OP_BLE_AT << 24) | ((eof + SOC_T_IFS - SOC_IFS_PORT_LAT - SOC_RADIO_EXTRA - SOC_TX_LATENCY) & 0xFFFFFF);
        t_cmd = SOC_REG(SOC_X_SYS_CYCLE);
        t_entry = c0;
        st = SOC_REG(SOC_RXC_STATUS);
        SOC_REG(SOC_IRQ_ACK) = SOC_IRQ_RX_END;
        SOC_REG(SOC_RXC_ARM) = 1;
        pending = 1;
    }
}

int main(void) {
    SOC_REG(SOC_RXC_CTRL) = 1 | (12u << 8);
    SOC_REG(SOC_RXC_ARM) = 1;
    SOC_REG(SOC_IRQ_EN) = SOC_IRQ_RX_END;
    csr_set(mie, 1u << 11);
    csr_set(mstatus, 1u << 3);
    for (const char *h = "lat"; *h; h++) mbx_put((uint8_t)*h);
    mbx_eop();
    for (;;) {
        __asm__ volatile ("wfi");
        if (pending) {
            pending = 0;
            mbx_put('l'); mbx_put32(t_entry); mbx_put32(t_cmd); mbx_put32(st); mbx_eop();
        }
    }
}
