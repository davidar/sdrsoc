/* SPDX-License-Identifier: MIT */
/* Firmware entry: NimBLE controller on the SDR's soft core. One thread: the LL's event loop; everything
 * time-critical runs in the radio and timer interrupts (ble_phy.c, soc_hal_timer.c). With SOC_OTRCP (make
 * native-otrcp / rv32-otrcp) OpenThread's radio co-processor runs beside it as one event on the same loop. */
#include "os/os.h"
#include "os/os_cputime.h"
#include "nimble/transport.h"
#include "sdrsoc/arch.h"
#include "sdrsoc/net.h"
#ifdef SOC_WDT_FEED
#include "sdrsoc/wdt.h"
#endif
#ifdef SOC_CORESTAT
#include "sdrsoc/corestat.h"
#endif
#ifdef SOC_OTRCP
#include "otrcp_regs.h"
#include "otrcp.h"
#endif

extern void os_mempool_module_init(void);
extern void os_msys_init(void);
extern void ble_ll_init(void);
extern void ble_ll_task(void *arg);

int main(void)
{
#ifdef SOC_CORESTAT
    soc_cs_init();
#endif
    soc_arch_init();
    os_mempool_module_init();
    os_msys_init();
    hal_timer_init(0, NULL);
    os_cputime_init(1000000);
    ble_ll_init();
#ifdef SOC_CORESTAT
    soc_cs_register();          /* vendor command 0xFFF6 (src/corestat.c) */
#endif
    ble_transport_init();
    ble_transport_hs_init();
    ble_transport_ll_init();
    soc_net_init();             /* RA sender etc. on a network-capable SoC (net/soc_net.c); off without SocFrames */
#ifdef SOC_OTRCP
    otrcp_init();               /* OpenThread's RCP as one event on the LL's queue (otrcp/src/system.c) */
#endif
#ifdef SOC_WDT_FEED
    soc_wdt_init();             /* the transmitters' owner kick (src/soc_wdt.c), after everything it watches exists */
#endif
    ble_ll_task(NULL);          /* ble_phy_init, then the LL event loop; never returns */
    return 0;
}

void soc_ext_isr(void)
{
    uint32_t pend = soc_rd(SOC_IRQ_PEND) & soc_rd(SOC_IRQ_EN);
    if (pend & SOC_IRQ_RX_HDR) ble_phy_isr_rx_hdr();
    if (pend & SOC_IRQ_RX_END) ble_phy_isr_rx_end();
    if (pend & SOC_IRQ_RX_WFR) ble_phy_isr_rx_wfr();
    if (pend & SOC_IRQ_TX_RES) ble_phy_isr_tx_res();
    if (pend & (SOC_IRQ_MBOX_RX | SOC_IRQ_MBOX_TX)) hci_mbox_isr();
    if (pend & SOC_X_IRQ_NET_RX) soc_net_isr();
#ifdef SOC_OTRCP
    if (pend & OTRCP_IRQ_MASK) otrcp_isr(pend & OTRCP_IRQ_MASK);
#endif
}
