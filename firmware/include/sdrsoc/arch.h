/* SPDX-License-Identifier: MIT */
/* What the port needs from the machine: MMIO, interrupts on/off, wait for interrupt, and the trap dispatch hook.
 * arch/rv32 implements these on the soft core; arch/native on a host process with a simulated SoC. */
#ifndef SDRSOC_ARCH_H
#define SDRSOC_ARCH_H
#include <stdint.h>
#include "sdrsoc/regs.h"

#ifdef SOC_NATIVE
uint32_t soc_rd(uint32_t off);
void soc_wr(uint32_t off, uint32_t v);
#else
static inline uint32_t soc_rd(uint32_t off) { return *(volatile uint32_t *)(SOC_MMIO_BASE + off); }
static inline void soc_wr(uint32_t off, uint32_t v) { *(volatile uint32_t *)(SOC_MMIO_BASE + off) = v; }
#endif

uint32_t soc_irq_save(void);         /* disable interrupts, return previous state */
void soc_irq_restore(uint32_t s);
int soc_irq_enabled(void);
void soc_wfi(void);                  /* sleep until an interrupt is pending (interrupts may be disabled) */
void soc_arch_init(void);

/* called by the trap handler */
void soc_timer_isr(void);            /* hal_timer.c */
void soc_ext_isr(void);              /* dispatches SOC_IRQ_PEND bits */
void ble_phy_isr_rx_hdr(void);
void ble_phy_isr_rx_end(void);
void ble_phy_isr_rx_wfr(void);
void ble_phy_isr_tx_res(void);
void hci_mbox_isr(void);

void soc_panic(const char *what, uint32_t a, uint32_t b);
#endif
