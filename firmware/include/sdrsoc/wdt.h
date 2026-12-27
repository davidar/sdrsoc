/* SPDX-License-Identifier: MIT */
/* The core's watchdog kick (src/soc_wdt.c; make WDT_FEED=1). */
#ifndef SDRSOC_WDT_H
#define SDRSOC_WDT_H
#include <stdint.h>

#ifndef SOC_WDT_CORE_INDEX
#define SOC_WDT_CORE_INDEX 0u             /* this core's index in X_SYS_WDT_FEED (single core: 0 = owns every class) */
#endif
#ifndef SOC_WDT_OWNER_US
#define SOC_WDT_OWNER_US 100000u          /* a queued RCP event older than this withholds the kick */
#endif

struct soc_wdt_stats {
    uint32_t present, kicks, withheld;
};
extern struct soc_wdt_stats soc_wdt_stats;
int soc_wdt_init(void);                   /* 1 = the register is there and kicks run */
#ifdef SOC_OTRCP
int otrcp_wdt_ok(uint32_t now_us);        /* the RCP's event has not waited longer than SOC_WDT_OWNER_US */
#endif
#endif
