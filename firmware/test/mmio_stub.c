/* SPDX-License-Identifier: MIT */
/* Just enough of arch/native for test/ccm_vec.c in the SOC_AES_HW build: the AES registers (arch/native/aes_model.c),
 * interrupts as a flag, panic. Counts the register accesses for test_ccm.py's report. */
#include <stdio.h>
#include <stdlib.h>
#include "sdrsoc/arch.h"
#include "aes_model.h"

unsigned long soc_stub_rd, soc_stub_wr;
static int irq_on = 1;
uint32_t soc_rd(uint32_t off) { soc_stub_rd++; return soc_aes_owns(off) ? soc_aes_rd(off) : 0; }
void soc_wr(uint32_t off, uint32_t v) { soc_stub_wr++; if (soc_aes_owns(off)) soc_aes_wr(off, v); }
uint32_t soc_irq_save(void) { uint32_t s = (uint32_t)irq_on; irq_on = 0; return s; }
void soc_irq_restore(uint32_t s) { irq_on = (int)s; }
int soc_irq_enabled(void) { return irq_on; }
void soc_panic(const char *what, uint32_t a, uint32_t b) { fprintf(stderr, "panic: %s %08x %08x\n", what, a, b); abort(); }
