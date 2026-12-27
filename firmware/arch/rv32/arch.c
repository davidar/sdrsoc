/* SPDX-License-Identifier: MIT */
#include <stdint.h>
#include "sdrsoc/arch.h"
#include "sdrsoc/corestat.h"

#define MSTATUS_MIE (1u << 3)
#define MIE_MTIE (1u << 7)
#define MIE_MEIE (1u << 11)

#ifdef SOC_CORESTAT
static uint32_t off_t0, isr_src;
#endif

uint32_t soc_irq_save(void)
{
    uint32_t s;
    __asm__ volatile("csrrc %0, mstatus, %1" : "=r"(s) : "r"(MSTATUS_MIE) : "memory");
#ifdef SOC_CORESTAT
    if (s & MSTATUS_MIE) {
        off_t0 = soc_cyc();                     /* the outermost save in thread code; handlers run with it clear */
    }
#endif
    return s & MSTATUS_MIE;
}

void soc_irq_restore(uint32_t s)
{
    if (s) {
#ifdef SOC_CORESTAT
        uint32_t d = soc_cyc() - off_t0;
        if (d > g_soc_cs.irqoff_max) {
            g_soc_cs.irqoff_max = d;
            g_soc_cs.irqoff_pc = (uint32_t)__builtin_return_address(0);
        }
        g_soc_cs.irqoff_long += d >= SOC_CS_LONG_CYC;
#endif
        __asm__ volatile("csrs mstatus, %0" ::"r"(MSTATUS_MIE) : "memory");
    }
}

int soc_irq_enabled(void)
{
    uint32_t s;
    __asm__ volatile("csrr %0, mstatus" : "=r"(s));
    return (s & MSTATUS_MIE) != 0;
}

#ifdef SOC_CORESTAT
void soc_wfi(void)
{
    static uint32_t frac;
    uint32_t t = soc_cyc();
    __asm__ volatile("wfi" ::: "memory");
    off_t0 = soc_cyc();                         /* asleep is not "interrupts off": the wake is what they waited for */
    uint32_t d = off_t0 - t + frac;
    g_soc_cs.idle_k += d >> 10;
    frac = d & 1023u;
}
#else
void soc_wfi(void) { __asm__ volatile("wfi" ::: "memory"); }
#endif

void soc_arch_init(void)
{
    soc_wr(SOC_IRQ_EN, 0);
    soc_wr(SOC_TMR_CMP_EN, 0);
    __asm__ volatile("csrs mie, %0" ::"r"(MIE_MTIE | MIE_MEIE));
    __asm__ volatile("csrs mstatus, %0" ::"r"(MSTATUS_MIE));
}

void soc_trap(uint32_t mcause, uint32_t mepc)
{
#ifdef SOC_CORESTAT
    uint32_t t0 = soc_cyc();
    if (mcause == 0x80000007u) {
        isr_src = SOC_CS_ISR_TIMER;
        int32_t late = (int32_t)(soc_rd(SOC_TMR_US) - soc_rd(SOC_TMR_CMP));
        soc_cs_max(&g_soc_cs.tmr_late_max, late > 0 ? (uint32_t)late : 0);
    } else {
        isr_src = soc_rd(SOC_IRQ_PEND) & soc_rd(SOC_IRQ_EN);
    }
#endif
    if (mcause == 0x80000007u) {
        soc_timer_isr();
    } else if (mcause == 0x8000000Bu) {
        soc_ext_isr();
#ifdef SOC_MBOX_CHUNK                             /* a mailbox with more to move comes straight back, ahead of the timer */
        if (soc_rd(SOC_TMR_CMP_EN) && (int32_t)(soc_rd(SOC_TMR_US) - soc_rd(SOC_TMR_CMP)) >= 0) {
            soc_timer_isr();
        }
#endif
    } else {
        soc_panic("trap", mcause, mepc);
    }
#ifdef SOC_CORESTAT
    uint32_t d = soc_cyc() - t0;
    if (d > g_soc_cs.isr_max) {
        g_soc_cs.isr_max = d;
        g_soc_cs.isr_max_src = isr_src;
    }
    g_soc_cs.isr_long += d >= SOC_CS_LONG_CYC;
#endif
}

void soc_panic(const char *what, uint32_t a, uint32_t b)
{
    (void)what;
    soc_wr(SOC_SYS_SCRATCH, a);
    soc_irq_save();
#ifdef SOC_CORESTAT
    soc_cs_panic(what, a, b);
#endif
    for (;;) {
        (void)b;
        soc_wfi();
    }
}

/* assert() from picolibc lands here */
void __assert_func(const char *file, int line, const char *func, const char *expr)
{
    (void)file; (void)func; (void)expr;
#ifdef SOC_CORESTAT
    soc_panic("assert", (uint32_t)line, (uint32_t)__builtin_return_address(0));
#else
    soc_panic("assert", (uint32_t)line, 0);
#endif
}
