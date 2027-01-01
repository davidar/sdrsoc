/* SPDX-License-Identifier: MIT */
/* Core health counters (make CORESTAT=1 -> SOC_CORESTAT; default off, and then nothing here is compiled in): is the
 * core fast enough for what it runs? Read with vendor command 0xFFF6 (OCF 0x3F6, answered in the LL task):
 *   parameters [0] page (0 core, 1 radio + HCI, 2 OpenThread RCP, 3 RfCat endpoint), optional [1] = 1: after the read the page's maxima and
 *   minima start again (counts never do, so a poller that clears gets the extremes of its own interval)
 *   returns [0] format (SOC_CS_FORMAT), [1] page, [2] pages in this firmware, [3] 0, then the page's u32s, little-endian,
 *   in the order of the structs below. Unknown page or length: 0x12. New fields are appended; readers take what is there.
 * "clocks" are the SoC clock (SOC_X_SYS_CYCLE), "stamps" samples of the radio (60 per us), max / min since the last clear.
 *
 * A panic (assert, trap) stops the core. It leaves a record in the last 64 bytes of RAM (soc_panic_rec; __panic_rec in
 * arch/rv32/soc.ld), sends the host an HCI Hardware Error event (0x10; code SOC_CS_HWERR_*), and sleeps for good. The
 * record survives holding the core and loading firmware: the host can read it from the held core's RAM, and the next boot
 * reports it in page 0. */
#ifndef SDRSOC_CORESTAT_H
#define SDRSOC_CORESTAT_H
#include <stdint.h>

#define SOC_CS_OCF          0x3F6
#define SOC_CS_FORMAT       1
#define SOC_CS_PAGES        4
#define SOC_CS_LONG_CYC     (100u * 120u)       /* "long": interrupts not served for 100 us (T_IFS leaves 144 us) */
#define SOC_CS_HWERR_ASSERT 0xA0
#define SOC_CS_HWERR_TRAP   0xA1
#define SOC_CS_ISR_TIMER    (1u << 31)          /* isr_max_src: the timer; else the SOC_IRQ_PEND bits served */

struct soc_cs_core {
    uint32_t uptime_us;         /* the 1 MHz counter (wraps) */
    uint32_t total_k, idle_k;   /* clocks / 1024: all, and asleep in wfi with nothing to do */
    uint32_t irqoff_max;        /* longest stretch with interrupts off in thread code, clocks */
    uint32_t irqoff_pc;         /* where it ended (return address) */
    uint32_t irqoff_long;       /* how many were "long" */
    uint32_t isr_max;           /* longest interrupt handler run, clocks */
    uint32_t isr_max_src;
    uint32_t isr_long;
    uint32_t tmr_late_max;      /* longest wait of an expired timer for its interrupt, us */
    uint32_t ev_age_max;        /* longest wait of an event on the LL queue, us (a late link layer or RCP) */
    uint32_t ev_age_fn;         /* its handler */
    uint32_t ev_run_max;        /* longest event handler, clocks */
    uint32_t ev_run_fn;
    uint32_t ev_depth_max;      /* most events queued at once */
    uint32_t stack_size, stack_free;            /* bytes; never-used bytes at the bottom, as far as the scan got */
    uint32_t wdt_kicks, wdt_withheld, wdt_gap_max;    /* the watchdog kick (WDT_FEED=1), gap in us */
    uint32_t boots;             /* starts since the RAM last lost the record */
    uint32_t panics;            /* panics in those starts; the last one: */
    uint32_t panic_what, panic_a, panic_b, panic_us;  /* 'asrt' line caller / 'trap' mcause mepc, its uptime */
};
struct soc_cs_radio {
    uint32_t ifs_late;          /* T_IFS replies given up as too late, links without encryption (0xFFF2 has the encrypted) */
    uint32_t ifs_max_used;      /* most time from a received frame's EOF to its reply's BLE_AT, stamps (limit 8668) */
    uint32_t arm_late;          /* frames whose BLE_AT went out after T: the check passed, the push took too long */
    uint32_t tx_fail;           /* frames the gateware did not send (late, busy, guard, preempted, cancelled) */
    uint32_t cen_min_lead;      /* least time left when a central's scheduled frame was armed, stamps (0xFFFFFFFF none) */
    uint32_t rx_wait_max;       /* longest wait of a received frame's EOF for its interrupt handler, stamps */
    uint32_t rx_aborts, deaf;
    uint32_t hci_rx_max;        /* most host bytes waiting in the mailbox (depth 1024) */
    uint32_t hci_rx_dropped;    /* host bytes the mailbox had no room for (gateware count since the image loaded, mod 2^16) */
    uint32_t hci_txq_max;       /* most packets queued towards the host */
    uint32_t hci_tx_lost;       /* packets for the host dropped: no queue entry */
    uint32_t evt_free_min, evt_lo_free_min, acl_free_min, msys_free_min;   /* fewest free buffers ever (not cleared) */
    uint32_t plain_defer;       /* PLAIN_FIT=1: PDUs held back on links without encryption because they would have been late */
    uint32_t plain_run;         /* most in a row since the last clear: many = a PDU too long for this core */
    uint32_t close_late;        /* receive windows armed after their end: the interrupt before them was served that late */
};
struct soc_cs_otrcp {
    uint32_t runs, run_max_us;  /* OpenThread's event: runs, longest */
    uint32_t fwd_n, fwd_max_us, fwd_sum_us;     /* received frame's EOF -> the first byte of the Spinel chunk after it */
    uint32_t go_n, go_max_us, go_sum_us;        /* the read of a request's last Spinel bytes -> its frame's GO */
    uint32_t rx_frames, rx_forwarded, rx_ring_max, rx_ring_dropped;
    uint32_t ev_dropped, spl_rx_max, spl_rx_dropped;
    uint32_t tx, tx_acked, tx_noack, tx_caf, tx_lost, tx_claim_retry, resets;
};
struct soc_cs_rfcat {           /* the RfCat endpoint's counters (rfcat.h, struct rfc_stats has their meaning); zeros without it */
    uint32_t msgs, bad_msgs, xmit, sent, refused, guard, lost, busy_retries;
    uint32_t rx_on, rx_frames, rx_crc_bad, rx_cut, rx_no_peer, rx_weak;
    uint32_t rx_dbm, rx_cs_dbm;     /* signed: the last frame's strength, and the carrier-sense threshold it met (-128: none), dBm */
};
struct soc_panic_rec { uint32_t magic, seen, boots, panics, what, a, b, us; };
#define SOC_PANIC_MAGIC     0x6D675043u         /* a historical value; host software checks it */
#define SOC_PANIC_ASSERT    0x74727361u         /* "asrt" */
#define SOC_PANIC_TRAP      0x70617274u         /* "trap" */

#ifdef SOC_CORESTAT
#include "sdrsoc/arch.h"
#define SOC_X_SYS_CYCLE     0x0018              /* R: free-running clock count */
extern struct soc_cs_core g_soc_cs;
extern struct soc_cs_radio g_soc_csr;
extern struct soc_cs_otrcp g_soc_cso;
static inline uint32_t soc_cyc(void) { return soc_rd(SOC_X_SYS_CYCLE); }
static inline void soc_cs_max(uint32_t *m, uint32_t v) { if (v > *m) *m = v; }
void soc_cs_init(void);                         /* first thing in main */
void soc_cs_register(void);                     /* after ble_ll_init: vendor command 0xFFF6 */
void soc_cs_idle(void);                         /* before a sleep, interrupts on: a few words of the stack scan */
void soc_cs_event_begin(uint32_t age_us, uint32_t fn);
void soc_cs_event_end(void);
void soc_phystat_corestat(struct soc_cs_radio *r);  /* ble_phy.c */
void soc_cs_panic(const char *what, uint32_t a, uint32_t b);
#ifdef SOC_OTRCP
void otrcp_cs_clear(void);
void otrcp_cs_page(void);                       /* otrcp/src/system.c: page 2 from the RCP's own counters */
#endif
#endif
#endif
