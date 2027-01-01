/* SPDX-License-Identifier: MIT */
/* Native execution of a single queued request. stdout is the write trace.
 * Each case starts in a fresh process. No network or hardware access. */
#include <assert.h>
#include <stdio.h>
#include "rfcat_ep.c"

extern unsigned software_owner(void);
static int away, busy, started;
void otrcp_kick(void) {}
void ble_ll_event_add(struct ble_npl_event *ev) { assert(0); }
uint32_t os_cputime_get32(void) { return 0; }
int os_cputime_timer_start(struct hal_timer *timer, uint32_t t) { return 0; }
void os_cputime_timer_stop(struct hal_timer *timer) {}
int soc_udp_send(const struct soc_udp_peer *peer, const uint8_t *p, uint32_t n) { assert(0); }

uint32_t soc_rd(uint32_t reg)
{
    switch (reg) {
    case SOC_X_OTR_TX_OWN: return SOC_OTR_OWN_OWNED | (busy && started ? SOC_OTR_OWN_BUSY : 0);
    case SOC_X_OTR_LO: return away ? SOC_OTR_LO_AWAY : 0;
    case SOC_CMD_SPACE: return 1;
    case SOC_X_OTR_CLK_LO: return 0;
    case SOC_TMR_US: return started ? DONE_LIMIT_US + 1 : 0;
    default: assert(0);
    }
}
void soc_wr(uint32_t reg, uint32_t v)
{
    assert(reg == SOC_X_OTR_TX_OWN || reg == SOC_CMD);
    printf("write %u %u\n", reg, v);
}

int main(int argc, char **argv)
{
    assert(argc == 2);
    away = !strcmp(argv[1], "away");
    busy = !strcmp(argv[1], "timeout");
    page9 = q_n = 1;
    q[0].f.n = 1;
    q[0].f.bytes[0] = 0x55;
    q[0].f.go = 0x22400000;
    next();
    if (!away) {
        assert(st == S_AIR);
        started = 1;
        tmr_event(&tmr_ev);
    }
    assert(st == S_IDLE && !q_n);
    assert(rfc_stats.reasons[away ? RFC_R_LO_AWAY : busy ? RFC_R_LOST : RFC_OK] == 1);
    printf("owner %u\n", software_owner());
}
