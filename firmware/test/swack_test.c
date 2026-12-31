/* SPDX-License-Identifier: MIT */
/* Host side of test/swack_test.py (make swack-test): one request a line on stdin,
 *   <psdu hex> <pending> <key hex or -> <ext hex> <fcnt> <csl> <phase> <period> <ies hex or ->
 * and one answer a line: "bad" (the header does not parse), "none" (no Enhanced ACK), or the acknowledgement in hex. */
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "swack.h"

static unsigned unhex(const char *s, uint8_t *out, unsigned max)
{
    unsigned n = 0;
    if (s[0] == '-') {
        return 0;
    }
    for (; s[0] && s[1] && n < max; s += 2, n++) {
        unsigned v;
        sscanf(s, "%2x", &v);
        out[n] = (uint8_t)v;
    }
    return n;
}

int main(void)
{
    char psdu_s[300], key_s[40], ext_s[20], ies_s[40];
    unsigned pending, fcnt, csl, phase, period;
    while (scanf("%299s %u %39s %19s %u %u %u %u %39s", psdu_s, &pending, key_s, ext_s, &fcnt, &csl, &phase, &period, ies_s) == 9) {
        uint8_t psdu[128], key[16], ext[8], ies[SWACK_IES_MAX], out[SWACK_MAX];
        unsigned len = unhex(psdu_s, psdu, sizeof psdu);
        struct aes128 aes;
        struct swack_mhr h;
        struct swack_enh e = {.pending = pending, .ext = ext, .fcnt = fcnt, .csl = csl, .csl_phase = (uint16_t)phase,
                              .csl_period = (uint16_t)period, .ies = ies};
        if (unhex(key_s, key, 16) == 16) {
            aes128_init(&aes, key);
            e.key = &aes;
        }
        unhex(ext_s, ext, 8);
        e.ies_len = (uint8_t)unhex(ies_s, ies, sizeof ies);
        if (!swack_parse(psdu, len, &h)) {
            puts("bad");
            continue;
        }
        unsigned n = swack_enh(&h, &e, out);
        if (!n) {
            puts("none");
            continue;
        }
        for (unsigned i = 0; i < n; i++) {
            printf("%02x", out[i]);
        }
        putchar('\n');
    }
    return 0;
}
