/* SPDX-License-Identifier: MIT */
/* Core health counters, vendor command 0xFFF6 and the panic record (include/sdrsoc/corestat.h). The measurements sit where the
 * thing happens: interrupts off and handlers in arch/rv32/arch.c, events in the bare NPL, the radio in ble_phy.c, the
 * mailbox in hci_mbox.c, the RCP in otrcp/src. */
#include <string.h>
#include "syscfg/syscfg.h"
#include "os/os.h"
#include "os/os_cputime.h"
#include "os/os_mempool.h"
#include "controller/ble_ll.h"
#include "controller/ble_ll_hci.h"
#include "sdrsoc/arch.h"
#include "sdrsoc/corestat.h"
#ifdef SOC_RFCAT
#include "sdrsoc/rfcat.h"
#endif
#ifdef SOC_WDT_FEED
#include "sdrsoc/wdt.h"
#endif

struct soc_cs_core g_soc_cs;
struct soc_cs_radio g_soc_csr = {.cen_min_lead = 0xFFFFFFFFu};
struct soc_cs_otrcp g_soc_cso;

#ifdef SOC_NATIVE
static struct soc_panic_rec rec_mem;
#define REC (&rec_mem)
#else
extern volatile struct soc_panic_rec __panic_rec[];     /* arch/rv32/soc.ld */
#define REC __panic_rec
extern uint32_t __stack_bottom[], __stack_top[];
#define PAINT 0xA5C35A3Cu
static uint32_t *scan;
static uint32_t *scan_end;              /* the lowest word known to have been used */
#endif

static uint32_t t_total;                /* the clock the total was last brought up to */
static uint32_t frac_total;
static uint32_t ev_t0, ev_fn;

static void total_update(void)
{
    uint32_t now = soc_cyc(), d = now - t_total + frac_total;
    t_total = now;
    g_soc_cs.total_k += d >> 10;
    frac_total = d & 1023u;
}

void soc_cs_init(void)
{
    if (REC->magic != SOC_PANIC_MAGIC) {
        REC->magic = SOC_PANIC_MAGIC;
        REC->boots = REC->panics = REC->what = REC->a = REC->b = REC->us = 0;
    }
    REC->boots++;
    t_total = soc_cyc();
#ifndef SOC_NATIVE
    uint32_t *sp = (uint32_t *)__builtin_frame_address(0) - 32;
    for (uint32_t *w = __stack_bottom; w < sp; w++) {
        *w = PAINT;
    }
    scan = __stack_bottom;
    scan_end = __stack_top;
#endif
}

void soc_cs_idle(void)
{
    total_update();
#ifndef SOC_NATIVE
    for (int k = 0; k < 8; k++) {
        if (scan >= scan_end || *scan != PAINT) {
            if (scan < scan_end) {
                scan_end = scan;
            }
            scan = __stack_bottom;
            return;
        }
        scan++;
    }
#endif
}

void soc_cs_event_begin(uint32_t age_us, uint32_t fn)
{
    if (age_us > g_soc_cs.ev_age_max) {
        g_soc_cs.ev_age_max = age_us;
        g_soc_cs.ev_age_fn = fn;
    }
    ev_fn = fn;
    ev_t0 = soc_cyc();
}

void soc_cs_event_end(void)
{
    if (ev_fn) {
        uint32_t d = soc_cyc() - ev_t0;
        if (d > g_soc_cs.ev_run_max) {
            g_soc_cs.ev_run_max = d;
            g_soc_cs.ev_run_fn = ev_fn;
        }
        ev_fn = 0;
    }
}

/* the core has stopped: say so on the way out. The event goes byte by byte into the HCI mailbox while there is room (the
 * gateware drains it); an end of packet first closes whatever the queue was in the middle of. */
void soc_cs_panic(const char *what, uint32_t a, uint32_t b)
{
    int trap = what[0] == 't';
    REC->panics++;
    REC->what = trap ? SOC_PANIC_TRAP : SOC_PANIC_ASSERT;
    REC->a = a;
    REC->b = b;
    REC->us = soc_rd(SOC_TMR_US);
    const uint8_t ev[4] = {4, 0x10, 1, trap ? SOC_CS_HWERR_TRAP : SOC_CS_HWERR_ASSERT};
    for (int k = -1; k < 5; k++) {
        for (uint32_t n = 0; soc_rd(SOC_MBX_TX_SPACE) == 0; n++) {
            if (n > 1000000u) {
                return;
            }
        }
        if (k < 0 || k == 4) {
            soc_wr(SOC_X_MBX_TX_EOP, 0);
        } else {
            soc_wr(SOC_MBX_TX, ev[k]);
        }
    }
}

static uint32_t pool_min_free(const char *name)
{
    struct os_mempool_info i;
    return os_mempool_get(name, &i) ? (uint32_t)i.omi_min_free : 0xFFFFFFFFu;
}

/* the maxima and minima start again; counts never do */
static void clear_extremes(uint8_t page)
{
    if (page == 0) {
        g_soc_cs.irqoff_max = g_soc_cs.irqoff_pc = g_soc_cs.isr_max = g_soc_cs.isr_max_src = g_soc_cs.tmr_late_max = 0;
        g_soc_cs.ev_age_max = g_soc_cs.ev_age_fn = g_soc_cs.ev_run_max = g_soc_cs.ev_run_fn = g_soc_cs.ev_depth_max = 0;
        g_soc_cs.wdt_gap_max = 0;
    } else if (page == 1) {
        g_soc_csr.ifs_max_used = g_soc_csr.rx_wait_max = g_soc_csr.hci_rx_max = g_soc_csr.hci_txq_max = g_soc_csr.plain_run = 0;
        g_soc_csr.cen_min_lead = 0xFFFFFFFFu;
    } else {
        g_soc_cso.fwd_max_us = g_soc_cso.go_max_us = g_soc_cso.rx_ring_max = g_soc_cso.spl_rx_max = 0;
#ifdef SOC_OTRCP
        otrcp_cs_clear();
#endif
    }
}

static int cs_vs_cmd(uint16_t ocf, const uint8_t *cmdbuf, uint8_t cmdlen, uint8_t *rspbuf, uint8_t *rsplen)
{
    (void)ocf;
    void *page = NULL;
    uint32_t n = 0;
    *rsplen = 0;
    if (cmdlen < 1 || cmdlen > 2 || cmdbuf[0] >= SOC_CS_PAGES || (cmdlen == 2 && cmdbuf[1] > 1)) {
        return BLE_ERR_INV_HCI_CMD_PARMS;
    }
    switch (cmdbuf[0]) {
    case 0:
        total_update();
        g_soc_cs.uptime_us = soc_rd(SOC_TMR_US);
#ifndef SOC_NATIVE
        g_soc_cs.stack_size = (uint32_t)((uint8_t *)__stack_top - (uint8_t *)__stack_bottom);
        g_soc_cs.stack_free = scan_end == __stack_top ? 0xFFFFFFFFu : (uint32_t)((uint8_t *)scan_end - (uint8_t *)__stack_bottom);
#endif
#ifdef SOC_WDT_FEED
        g_soc_cs.wdt_kicks = soc_wdt_stats.kicks;
        g_soc_cs.wdt_withheld = soc_wdt_stats.withheld;
#endif
        g_soc_cs.boots = REC->boots;
        g_soc_cs.panics = REC->panics;
        g_soc_cs.panic_what = REC->what;
        g_soc_cs.panic_a = REC->a;
        g_soc_cs.panic_b = REC->b;
        g_soc_cs.panic_us = REC->us;
        page = &g_soc_cs;
        n = sizeof(g_soc_cs);
        break;
    case 1:
        g_soc_csr.hci_rx_dropped = soc_rd(SOC_X_MBX_RX_DROPPED);
        soc_phystat_corestat(&g_soc_csr);
        g_soc_csr.evt_free_min = pool_min_free("transport_pool_evt");
        g_soc_csr.evt_lo_free_min = pool_min_free("transport_pool_evt_lo");
        g_soc_csr.acl_free_min = pool_min_free("transport_pool_acl");
        g_soc_csr.msys_free_min = pool_min_free("msys_1");
        page = &g_soc_csr;
        n = sizeof(g_soc_csr);
        break;
    case 2:
#ifdef SOC_OTRCP
        otrcp_cs_page();
#endif
        page = &g_soc_cso;
        n = sizeof(g_soc_cso);
        break;
    default: {
        static struct soc_cs_rfcat r;
#ifdef SOC_RFCAT
        r = (struct soc_cs_rfcat){rfc_stats.msgs, rfc_stats.bad_msgs, rfc_stats.xmit, rfc_stats.sent, rfc_stats.refused,
                                  rfc_stats.guard, rfc_stats.lost, rfc_stats.busy_retries, rfc_stats.rx_on, rfc_stats.rx_frames,
                                  rfc_stats.rx_crc_bad, rfc_stats.rx_cut, rfc_stats.rx_no_peer, rfc_stats.rx_weak, (uint32_t)rfc_stats.rx_dbm, (uint32_t)rfc_stats.rx_cs_dbm};
#endif
        page = &r;
        n = sizeof r;
        break;
    }
    }
    rspbuf[0] = SOC_CS_FORMAT;
    rspbuf[1] = cmdbuf[0];
#ifdef SOC_OTRCP
    rspbuf[2] = SOC_CS_PAGES;
#else
    rspbuf[2] = SOC_CS_PAGES - 1;
#endif
    rspbuf[3] = 0;
    uint32_t s = soc_irq_save();                          /* a snapshot against the interrupt handlers */
    memcpy(rspbuf + 4, page, n);
    if (cmdlen == 2 && cmdbuf[1]) {
        clear_extremes(cmdbuf[0]);
    }
    soc_irq_restore(s);
    *rsplen = (uint8_t)(4 + n);
    return 0;
}

static struct ble_ll_hci_vs_cmd cs_vs = BLE_LL_HCI_VS_CMD(SOC_CS_OCF, cs_vs_cmd);
_Static_assert(4 + sizeof(struct soc_cs_core) + 6 <= MYNEWT_VAL(BLE_TRANSPORT_EVT_SIZE), "0xFFF6 page 0 longer than an event buffer");
_Static_assert(4 + sizeof(struct soc_cs_otrcp) + 6 <= MYNEWT_VAL(BLE_TRANSPORT_EVT_SIZE), "0xFFF6 page 2 longer than an event buffer");

void soc_cs_register(void) { ble_ll_hci_vs_register(&cs_vs, 1); }
