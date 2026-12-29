/* SPDX-License-Identifier: MIT */
/* For the programs in this directory: the firmware's registers, what the registers do that it does not use and regs.h leaves out, and
   CSR access. */
#ifndef PROGRAMS_SOC_H
#define PROGRAMS_SOC_H
#include <stdint.h>
#include "sdrsoc/regs.h"

/* SOC_X_SYS_CYCLE         R: clock counter
   SOC_X_SYS_RAMSIZE       R: RAM bytes
   SOC_X_SYS_MSIP          RW: [0] machine software interrupt
   SOC_X_SYS_GPIO_OUT      RW: 32 output bits (Soc.gpio_out)
   SOC_X_SYS_NOW           R: [23:0] live stamp (no latching)
   SOC_X_MBX_TX_SPACING    RW: [15:0] clocks between the SoC's packet words */
#define SOC_MBX_RX_VALID    (1u << 8)
#define SOC_MBX_RX_EOP      (1u << 9)   /* the host's end-of-packet mark on this byte */

#define SOC_REG(off) (*(volatile uint32_t *)(SOC_MMIO_BASE + (off)))
#define csr_read(csr) ({ uint32_t v_; __asm__ volatile ("csrr %0, " #csr : "=r"(v_)); v_; })
#define csr_write(csr, v) __asm__ volatile ("csrw " #csr ", %0" :: "rK"(v))
#define csr_set(csr, v) __asm__ volatile ("csrs " #csr ", %0" :: "rK"(v))
#define csr_clear(csr, v) __asm__ volatile ("csrc " #csr ", %0" :: "rK"(v))
#define MCAUSE_TIMER 0x80000007u
#define MCAUSE_EXT   0x8000000Bu
static inline void mbx_put(uint8_t b) { SOC_REG(SOC_MBX_TX) = b; }      /* waits in hardware while the FIFO is full */
static inline void mbx_put32(uint32_t v) { for (int k = 0; k < 4; k++) mbx_put((uint8_t)(v >> (8 * k))); }
static inline void mbx_eop(void) { SOC_REG(SOC_X_MBX_TX_EOP) = 0; }
#endif
