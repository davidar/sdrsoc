/* SPDX-License-Identifier: MIT */
/* Exercise the endpoint queue with radio.c's strong claim/release hooks.
 * The register model grants only when idle. Drive retry events by hand. */
#include <assert.h>
#include <stdio.h>
#include "../src/rfcat_ep.c"

static unsigned idle, owned, claims_written, releases, timers;

void otrcp_kick(void) {}
int soc_udp_send(const struct soc_udp_peer *peer, const uint8_t *p, uint32_t n) { return 1; }
void ble_ll_event_add(struct ble_npl_event *ev) { assert(0); }
uint32_t os_cputime_get32(void) { return 0; }
int os_cputime_timer_start(struct hal_timer *timer, uint32_t t) { timers++; return 0; }
void os_cputime_timer_stop(struct hal_timer *timer) {}

uint32_t soc_rd(uint32_t off)
{
    if (off == SOC_X_OTR_LO) return SOC_OTR_LO_AWAY;
    assert(off == SOC_X_OTR_TX_OWN);
    return owned;
}

void soc_wr(uint32_t off, uint32_t v)
{
    assert(off == SOC_X_OTR_TX_OWN);
    if (v == SOC_OTR_OWN_CLAIM) {
        claims_written++;
        if (idle) owned = SOC_OTR_OWN_OWNED;
    } else {
        assert(v == 0 && owned);
        releases++;
        owned = 0;
    }
}

int main(void)
{
    page9 = 1;
    for (unsigned retry = 0; retry <= 1; retry++) {
        idle = !retry;
        q_n = 1;
        next();
        if (retry) {
            assert(st == S_CLAIM && timers == 1 && !owned);
            idle = 1;
            tmr_event(&tmr_ev);
        }
        assert(st == S_IDLE && !q_n && rfc_stats.reasons[RFC_R_LO_AWAY] == retry + 1);
        unsigned released = !owned && releases == retry + 1;

        /* Even if the FPGA expires the lease, the next claim must consult it. */
        owned = idle = 0;
        unsigned before = claims_written;
        assert(!otrcp_ext_tx_claim(result_cb));
        assert(claims_written == before + 1);
        assert(released);
    }
    puts("LO away after immediate and retried claims releases both owners");
    return 0;
}
