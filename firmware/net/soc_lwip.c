/* SPDX-License-Identifier: MIT */
/* The SocFrames page (sdrsoc/regs.h) under net/net_lwip.c: the drop-in for net/soc_net.c in a build with LWIP=1
 * (Makefile). Same contract as soc_net.c: runs from the LL task's event queue; the SocFrames interrupt (level) masks
 * itself and posts an event; each event takes at most one received frame, then re-posts itself if more wait; one
 * callout carries the RA and lwIP timers. A SoC without the page (SOC_X_NET_ID reads 0) leaves all of this off.
 * Build options as for soc_net.c (NET_MAC, NET_ULA), plus SOC_MDNS_HOST / SOC_MDNS_SERVICES for SOC_NET_MDNS. */
#include <stdint.h>
#include <string.h>
#include "os/os.h"
#include "os/os_cputime.h"
#include "nimble/nimble_npl.h"
#include "controller/ble_ll.h"
#ifdef SOC_RFCAT
#include "sdrsoc/rfcat.h"
#endif
#include "sdrsoc/arch.h"
#include "sdrsoc/net.h"
#include "sdrsoc/net_lwip.h"

#ifndef SOC_NET_MAC
#define SOC_NET_MAC 0x02, 0x00, 0x00, 0x00, 0x00, 0x01
#endif
#ifndef SOC_NET_ULA_PREFIX
#define SOC_NET_ULA_PREFIX 0xfd, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00
#endif
#ifndef SOC_MDNS_HOST
#define SOC_MDNS_HOST "sdrsoc"
#endif
#ifndef SOC_MDNS_SERVICES
#define SOC_MDNS_SERVICES ""
#endif
#define TX_WAIT_READS 256u      /* a full TX FIFO drains in a few us (bus clock); give up after this many polls */

static const uint8_t own_mac[6] = {SOC_NET_MAC};
static const uint8_t ula[8] = {SOC_NET_ULA_PREFIX};

struct soc_net_stats soc_net_stats;
static uint32_t rxw[NETL_MAX_WORDS];
static struct ble_npl_event net_ev;
static struct ble_npl_callout net_co;

int netl_output(const uint32_t *words, uint32_t len)
{
    uint32_t n = (len + 2u + 3u) / 4u;
    for (uint32_t k = 0;; k++) {
        uint32_t sp = soc_rd(SOC_X_NET_TX_SPACE);
        if ((sp & (1u << 31)) && (sp & 0xFFFFu) >= n) {
            break;
        }
        if (k == TX_WAIT_READS) {
            soc_net_stats.tx_busy++;
            return 0;
        }
    }
    for (uint32_t k = 0; k < n; k++) {
        soc_wr(SOC_X_NET_TX_DATA, words[k]);
    }
    soc_wr(SOC_X_NET_TX_COMMIT, len);
    return 1;
}

#ifdef SOC_RFCAT
int soc_net_frame_out(const uint32_t *words, uint32_t len) { return netl_output(words, len); }
#endif

static void net_poll(struct ble_npl_event *ev)
{
    (void)ev;
    uint32_t now = os_cputime_get32();
    soc_net_stats.polls++;
    uint32_t st = soc_rd(SOC_X_NET_RX_STAT);
    if (st & (1u << 31)) {
        uint32_t len = st & 0xFFFFu;
        uint32_t n = (len + 2u + 3u) / 4u;
        if (len <= NETL_MAX_FRAME) {
            for (uint32_t k = 0; k < n; k++) {
                rxw[k] = soc_rd(SOC_X_NET_RX_DATA);
            }
        }
        soc_wr(SOC_X_NET_RX_DONE, 1);
        soc_net_stats.rx_frames++;
        if (len <= NETL_MAX_FRAME) {
            netl_input((const uint8_t *)rxw + 2, len, now);
        }
    }
    uint32_t wait = netl_poll(now);
    /* soc_net.c's counters, from net_lwip's (rx_ignored = everything net_lwip did not answer itself or hand on) */
    soc_net_stats.rx_bad = netl_stats.rx_bad;
    soc_net_stats.rx_ignored = netl_stats.rx_ignored + netl_stats.rx_fabric;
    soc_net_stats.rs_seen = netl_stats.rs_seen;
    soc_net_stats.ra_sent = netl_stats.ra_sent;
    if (soc_rd(SOC_X_NET_RX_STAT) & (1u << 31)) {
        ble_ll_event_add(&net_ev);
    } else {
        uint32_t s = soc_irq_save();
        soc_wr(SOC_IRQ_EN, soc_rd(SOC_IRQ_EN) | SOC_X_IRQ_NET_RX);
        soc_irq_restore(s);
    }
    ble_npl_callout_reset(&net_co, (ble_npl_time_t)wait);
}

void soc_net_isr(void)
{
    soc_wr(SOC_IRQ_EN, soc_rd(SOC_IRQ_EN) & ~SOC_X_IRQ_NET_RX);
    ble_ll_event_add(&net_ev);
}

int soc_net_init(void)
{
    if (soc_rd(SOC_X_NET_ID) != SOC_X_NET_ID_VALUE) {
        return 0;
    }
    ble_npl_event_init(&net_ev, net_poll, NULL);
    ble_npl_callout_init(&net_co, &g_ble_ll_data.ll_evq, net_poll, NULL);
    netl_init(own_mac, ula, SOC_MDNS_HOST, SOC_MDNS_SERVICES, os_cputime_get32());
    ble_npl_callout_reset(&net_co, 1000);
    uint32_t s = soc_irq_save();
    soc_wr(SOC_IRQ_EN, soc_rd(SOC_IRQ_EN) | SOC_X_IRQ_NET_RX);
    soc_irq_restore(s);
    return 1;
}
