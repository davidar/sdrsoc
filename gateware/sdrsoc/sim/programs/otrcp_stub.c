/* SPDX-License-Identifier: MIT */
/* Stub firmware for the OT RCP read paths (sdrsoc/otrcp_regs.py; bench otrcp_bench.py, tests/test_otrcp.py). A hook server on the SPINEL mailbox (IO page 9), so the second mailbox is
   exercised by every exchange: each host datagram (op_rcp_mailbox bytes, the end mark on the last) is one request, answered by
   one datagram. Integers little-endian.
     'R' a32        -> 'r' v32               read the IO register at offset a (SOC_REG)
     'W' a32 v32    -> 'w'                   write it
     'C' w32        -> 'c'                   one radio command word into SOC_CMD
     'F'            -> 'f' desc sof us bytes  the head captured frame (desc 0 = none), then RX_POP
     'E'            -> 'e' w32               pop the event FIFO (0 = empty)
     'T' slot n b.. -> 't' own w32           ot-rcp's transmit: claim, PUSH3/PUSH the PHR (n + 2) and the n MPDU
                                             bytes, GO on slot, wait for a transmit result, release. own = TX_OWN
                                             after the claim (bit 0 = granted; not granted: no words, w32 = 0)
   At start: "OT" + X_OTR_ID + X_OTR_CAPS. Polling only (the IRQ bits are read through 'R' SOC_IRQ_PEND). */
#include "soc.h"
#include "otrcp_regs.h"

#define R(off) SOC_REG(off)

static void put(uint8_t b) { R(SOC_X_SMBX_TX) = b; }
static void put32(uint32_t v) { for (int k = 0; k < 4; k++) put((uint8_t)(v >> (8 * k))); }
static void eop(void) { R(SOC_X_SMBX_TX_EOP) = 0; }
static uint32_t get32(const uint8_t *p) { return p[0] | p[1] << 8 | p[2] << 16 | (uint32_t)p[3] << 24; }

void trap_handler(uint32_t cause) { (void)cause; }

static void transmit(const uint8_t *p, uint32_t len) {
    uint32_t slot = p[0], n = p[1];
    (void)len;
    R(SOC_X_OTR_TX_OWN) = SOC_OTR_OWN_CLAIM;
    uint32_t own = R(SOC_X_OTR_TX_OWN);
    put('t'); put32(own);
    if (!(own & SOC_OTR_OWN_OWNED)) { put32(0); eop(); return; }
    uint8_t fr[130];
    fr[0] = (uint8_t)(n + 2);
    for (uint32_t k = 0; k < n; k++) fr[1 + k] = p[2 + k];
    uint32_t len3 = (n + 1) - (n + 1) % 3, k = 0;
    for (; k < len3; k += 3) R(SOC_CMD) = OP_PUSH3 << 24 | fr[k] | fr[k + 1] << 8 | (uint32_t)fr[k + 2] << 16;
    for (; k < n + 1; k++) R(SOC_CMD) = OP_PUSH << 24 | fr[k];
    R(SOC_CMD) = OP_GO << 24 | slot;
    uint32_t w = 0;
    for (uint32_t tries = 0; tries < 200000; tries++) {
        uint32_t e = R(SOC_X_OTR_EV_POP);
        if (e && (e >> 26) == SRC_MAC) { w = e; break; }
    }
    R(SOC_X_OTR_TX_OWN) = 0;
    put32(w); eop();
}

int main(void) {
    static uint8_t buf[300];
    uint32_t n = 0;
    put('O'); put('T'); put32(R(SOC_X_OTR_ID)); put32(R(SOC_X_OTR_CAPS)); eop();
    for (;;) {
        uint32_t x = R(SOC_X_SMBX_RX);
        if (!(x & SOC_OTR_SMBX_VALID)) continue;
        if (n < sizeof buf) buf[n++] = (uint8_t)x;
        if (!(x & SOC_OTR_SMBX_EOP)) continue;
        switch (buf[0]) {
        case 'R': put('r'); put32(R(get32(buf + 1))); eop(); break;
        case 'W': R(get32(buf + 1)) = get32(buf + 5); put('w'); eop(); break;
        case 'C': R(SOC_CMD) = get32(buf + 1); put('c'); eop(); break;
        case 'E': put('e'); put32(R(SOC_X_OTR_EV_POP)); eop(); break;
        case 'F': {
            uint32_t d = R(SOC_X_OTR_RX_DESC);
            put('f'); put32(d); put32(R(SOC_X_OTR_RX_SOF)); put32(R(SOC_X_OTR_RX_SOF_US));
            uint32_t nb = d & SOC_OTR_DESC_LEN_MASK;
            for (uint32_t k = 0; k < nb; k += 4) {
                uint32_t v = R(SOC_X_OTR_RX_BUF + k);
                for (uint32_t j = k; j < k + 4 && j < nb; j++, v >>= 8) put((uint8_t)v);
            }
            eop();
            if (d) R(SOC_X_OTR_RX_POP) = 0;
            break;
        }
        case 'T': transmit(buf + 1, n - 1); break;
        default: put('?'); eop();
        }
        n = 0;
    }
}
