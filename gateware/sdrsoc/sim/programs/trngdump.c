/* SPDX-License-Identifier: MIT */
/* TRNG dump, for measuring the source's entropy on hardware: streams the ring-oscillator source's raw words, restart bursts, debiased bytes and status. Mailbox packets (little-endian
   u32s), in a cycle of four bursts:
   'r' 64 raw 32-bit words   256 bytes of CONTIGUOUS raw bits (2048 consecutive samples): the burst is captured into
                             RAM first and retaken if the raw FIFO dropped a word during it (SOC_RNG_STAT[5]); the
                             mailbox drains a byte per 64 clocks while the source makes a word per 32, so words could
                             not be sent as they arrive. Bursts are not contiguous with each other.
   'R' 64 raw 32-bit words   a restart burst: rings stopped (fixed state), restarted, and the first 2048 raw bits
                             after the restart (SP 800-90B 3.1.4 restart test; one per cycle, after the 3rd 'r')
   'd' 64 debiased bytes     SOC_RNG pops (the conditioned output path NimBLE reads; after the 4th 'r')
   'S' stat ones_last sent retries dec restarts settle mask   after the 1st 'r': SOC_RNG_STAT, its ones-in-65536
                             field, 'r' words sent so far, bursts retaken, SOC_RNG_DEC, 'R' bursts sent so far,
                             SOC_RNG_SETTLE, SOC_RNG_MASK
   Host -> CPU: 'D' n        set SOC_RNG_DEC to n (log2 raw-bit decimation)
                'K' lo hi    set SOC_RNG_SETTLE to hi:lo (raw-bit instants discarded after each enable)
                'M' lo hi    set SOC_RNG_MASK to hi:lo (ring enables, frequency counter ring/on/window)
                'Q'          wait (up to 1 s) for a valid SOC_RNG_FREQ, then send 'F' SOC_RNG_MASK SOC_RNG_FREQ (u32s;
                             [31] of the second clear on a timeout)
   This firmware measures the source, so it starts at dec 0 and settle 0 (not the gateware's reset values 6 and 128);
   the host sets both before it keeps any data. With settle n, column j of an 'R' burst is the ring state after
   (n + 1 + j) * 2^dec clocks of running (amaranth_crypto.trng). */
#include "soc.h"

void trap_handler(uint32_t cause) { (void)cause; }

static uint32_t buf[64];
static uint32_t retries;

/* Capture 64 consecutive raw words into buf. restart: stop the rings first and start them just before the capture. */
static void capture(int restart) {
    for (;;) {
        if (restart) {
            SOC_REG(SOC_RNG_STAT) = 0;               /* rings off: every ring parks in its fixed state */
            for (volatile int k = 0; k < 64; k++) ;
        }
        while (SOC_REG(SOC_RNG_STAT) & (1u << 4)) (void)SOC_REG(SOC_RNG_RAW);  /* drain stale words */
        SOC_REG(SOC_RNG_STAT) = 2;                   /* rings on; clears the dropped flag; health flags stay sticky */
        for (int k = 0; k < 64; k++) {
            while (!(SOC_REG(SOC_RNG_STAT) & (1u << 4))) ;
            buf[k] = SOC_REG(SOC_RNG_RAW);
        }
        if (!(SOC_REG(SOC_RNG_STAT) & (1u << 5))) return;
        retries++;
    }
}

static void send_buf(uint8_t tag) {
    mbx_put(tag);
    for (int k = 0; k < 64; k++) mbx_put32(buf[k]);
    mbx_eop();
}

static void freq_report(void) {
    uint32_t t0 = SOC_REG(SOC_X_SYS_CYCLE), f;
    while (!((f = SOC_REG(SOC_RNG_FREQ)) >> 31) && SOC_REG(SOC_X_SYS_CYCLE) - t0 < 120000000u) ;
    mbx_put('F'); mbx_put32(SOC_REG(SOC_RNG_MASK)); mbx_put32(f); mbx_eop();
}

static void host_commands(void) {
    static uint8_t cmd[4]; static int n;
    while (SOC_REG(SOC_MBX_RX_LEVEL)) {
        uint32_t r = SOC_REG(SOC_MBX_RX);
        if (!(r & SOC_MBX_RX_VALID)) break;
        if (n < 4) cmd[n++] = (uint8_t)r;
        if (r & SOC_MBX_RX_EOP) {
            if (n == 2 && cmd[0] == 'D') SOC_REG(SOC_RNG_DEC) = cmd[1] & 15;
            if (n == 3 && cmd[0] == 'K') SOC_REG(SOC_RNG_SETTLE) = (cmd[1] | (uint32_t)cmd[2] << 8) & 0xFFF;
            if (n == 3 && cmd[0] == 'M') SOC_REG(SOC_RNG_MASK) = cmd[1] | (uint32_t)cmd[2] << 8;
            if (n == 1 && cmd[0] == 'Q') freq_report();
            n = 0;
        }
    }
}

int main(void) {
    uint32_t sent = 0, burst = 0, restarts = 0;
    SOC_REG(SOC_RNG_DEC) = 0;                        /* measurement defaults: every sample, nothing discarded */
    SOC_REG(SOC_RNG_SETTLE) = 0;
    SOC_REG(SOC_RNG_STAT) = 2 | 1;                   /* rings on, raw mode off, clear the health flags */
    for (;;) {
        host_commands();
        capture(0);
        send_buf('r');
        sent += 64; burst++;
        if ((burst & 3) == 1) {
            uint32_t st = SOC_REG(SOC_RNG_STAT);
            mbx_put('S'); mbx_put32(st); mbx_put32(st >> 16); mbx_put32(sent); mbx_put32(retries);
            mbx_put32(SOC_REG(SOC_RNG_DEC)); mbx_put32(restarts); mbx_put32(SOC_REG(SOC_RNG_SETTLE));
            mbx_put32(SOC_REG(SOC_RNG_MASK)); mbx_eop();
        }
        if ((burst & 3) == 3) {
            capture(1);
            send_buf('R');
            restarts++;
        }
        if ((burst & 3) == 0) {
            mbx_put('d');
            for (int k = 0; k < 64; k++) { uint32_t r; do r = SOC_REG(SOC_RNG); while (!(r >> 31)); mbx_put((uint8_t)r); }
            mbx_eop();
        }
    }
}
