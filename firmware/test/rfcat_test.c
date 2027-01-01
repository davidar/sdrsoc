/* SPDX-License-Identifier: MIT */
/* Host tests of the RfCat frame builder (src/rfcat_bits.c): known answers from TI's documents and the raw-path rules.
 * make rfcat-test */
#include <stdio.h>
#include <string.h>
#include "sdrsoc/rfcat.h"

static int fails;
#define CHECK(c, ...) do { if (!(c)) { fails++; printf("FAIL %s:%d: ", __FILE__, __LINE__); printf(__VA_ARGS__); printf("\n"); } } while (0)

static void set_freq(uint8_t *img, double hz)
{
    uint32_t f = (uint32_t)(hz * 65536.0 / 24e6 + 0.5);
    img[RFC_FREQ2] = (uint8_t)(f >> 16);
    img[RFC_FREQ1] = (uint8_t)(f >> 8);
    img[RFC_FREQ0] = (uint8_t)f;
}

static void remote_like(uint8_t *img)
{
    rfc_image_reset(img);
    set_freq(img, 2436e6);
    img[RFC_CHANNR] = 0;
    img[RFC_MDMCFG4] = 0x0F;          /* DRATE_E 15, M 85: 999.0 kbaud (what rflib's setMdmDRate(1e6) writes) */
    img[RFC_MDMCFG3] = 85;
    img[RFC_MDMCFG2] = 0x10;          /* GFSK, sync mode 0 */
    img[RFC_PKTCTRL0] = 0x00;         /* fixed length, no CRC, no whitening */
    img[RFC_DEVIATN] = 0x73;          /* 257.8 kHz: the modulator's code 66 */
}

static uint16_t dn502(const uint8_t *p, unsigned n)
{
    uint16_t crcReg = 0xFFFF;
    for (unsigned j = 0; j < n; j++) {
        uint8_t crcData = p[j];
        for (int i = 0; i < 8; i++) {
            if (((crcReg & 0x8000) >> 8) ^ (crcData & 0x80)) crcReg = (uint16_t)((crcReg << 1) ^ 0x8005);
            else crcReg = (uint16_t)(crcReg << 1);
            crcData <<= 1;
        }
    }
    return crcReg;
}

int main(void)
{
    /* DN509: the PN9 sequence from all ones starts FF E1 1D 9A ED 85 33 24 EA 7A D2 39 70 97 57 0A */
    static const uint8_t pn9[16] = {0xFF, 0xE1, 0x1D, 0x9A, 0xED, 0x85, 0x33, 0x24,
                                    0xEA, 0x7A, 0xD2, 0x39, 0x70, 0x97, 0x57, 0x0A};
    uint8_t z[16] = {0};
    rfc_pn9(z, 16);
    CHECK(!memcmp(z, pn9, 16), "PN9 %02x %02x %02x %02x", z[0], z[1], z[2], z[3]);
    /* DN502 section 3's routine (x16 + x15 + x2 + 1, MSB first, from 0xFFFF; no published result there) against
     * ours on DN502's own buffer and 1000 pseudo-random buffers; plus the catalogue check value of this parameter set
     * (CRC-16/CMS: "123456789" -> 0xAEE7) */
    static const uint8_t d502[6] = {0, 1, 2, 3, 4, 5};
    CHECK(rfc_crc16(d502, 6, 0xFFFF) == dn502(d502, 6), "CRC dn502 buffer");
    uint32_t seed = 1;
    for (int t = 0; t < 1000; t++) {
        uint8_t b[40];
        unsigned n = (unsigned)(t % 40);
        for (unsigned k = 0; k < n; k++) { seed = seed * 1103515245u + 12345u; b[k] = (uint8_t)(seed >> 16); }
        if (rfc_crc16(b, n, 0xFFFF) != dn502(b, n)) { CHECK(0, "CRC random %d", t); break; }
    }
    uint16_t c = rfc_crc16((const uint8_t *)"123456789", 9, 0xFFFF);
    CHECK(c == 0xAEE7u, "CRC check value %04x", c);

    uint8_t img[RFC_IMG_LEN];
    struct rfc_frame f;
    rfc_image_reset(img);
    CHECK(img[RFC_PARTNUM] == 0x91 && img[RFC_SYNC1] == 0xD3 && img[RFC_SYNC0] == 0x91 && img[RFC_PKTCTRL0] == 0x45,
          "reset image");

    /* a remote-control-shaped frame: client-built bytes (MSB first), 1 Mbit/s, DEVIATN 0x73 = 257.8 kHz = code 66 */
    remote_like(img);
    uint8_t data[20];
    for (unsigned k = 0; k < sizeof data; k++) data[k] = (uint8_t)(0x55 ^ (k * 37));
    int r = rfc_build(img, 2440, data, 20, 20, 0, 0, &f);
    CHECK(r == RFC_OK, "remote build: %s", rfc_reason_name(r));
    CHECK(f.n == 20 && f.rate == 0 && f.step == (uint8_t)((2436 - 2440 + 60) % 60), "n %u rate %u step %u", f.n, f.rate, f.step);
    CHECK(f.dev == 66 && f.lead == RFC_LEAD, "dev %u lead %u", f.dev, f.lead);
    CHECK(f.go == (0x22u << 24 | 66u << 16 | RFC_LEAD << 8 | 0u << 6 | 56u), "go %08x", f.go);
    for (unsigned k = 0; k < 20; k++) {
        uint8_t rv = 0;
        for (int b = 0; b < 8; b++) if (data[k] >> b & 1) rv |= (uint8_t)(0x80 >> b);
        CHECK(f.bytes[k] == rv, "byte %u: %02x vs %02x", k, f.bytes[k], rv);
    }
    CHECK(f.air_us == 162, "air %u", f.air_us);
    /* 200 zero bits in a row: CW-like */
    uint8_t zeros[30] = {0};
    CHECK(rfc_build(img, 2440, zeros, 30, 30, 0, 0, &f) == RFC_R_CW, "cw zeros");
    /* whitening breaks the run */
    img[RFC_PKTCTRL0] = 0x40;
    CHECK(rfc_build(img, 2440, zeros, 30, 30, 0, 0, &f) == RFC_OK, "white zeros");
    img[RFC_PKTCTRL0] = 0x00;

    /* packet with preamble, sync, variable length, CRC, whitening: compare with a hand assembly */
    rfc_image_reset(img);
    set_freq(img, 2440e6);
    img[RFC_MDMCFG4] = 0x0D; img[RFC_MDMCFG3] = 85;              /* 249.75 kbaud */
    img[RFC_DEVIATN] = 0x53;                                       /* 64.45 kHz -> code 17 (66.4 kHz) */
    img[RFC_MDMCFG2] = 0x12; img[RFC_MDMCFG1] = 0x22;             /* GFSK, 16-bit sync; 4 preamble bytes */
    img[RFC_PKTCTRL0] = 0x45;                                      /* white, CRC, variable */
    static const uint8_t p3[3] = {0x41, 0x42, 0x43};
    r = rfc_build(img, 2440, p3, 3, 3, 0, 0, &f);
    CHECK(r == RFC_OK, "packet: %s", rfc_reason_name(r));
    uint8_t want[4 + 2 + 6];
    memset(want, 0xAA, 4);
    want[4] = 0xD3; want[5] = 0x91;
    want[6] = 0x03; want[7] = 0x41; want[8] = 0x42; want[9] = 0x43;
    uint16_t wc = dn502(want + 6, 4);
    want[10] = (uint8_t)(wc >> 8); want[11] = (uint8_t)wc;
    rfc_pn9(want + 6, 6);
    CHECK(f.n == 12 && f.rate == 3 && f.dev == 17 && f.step == 0, "packet shape n %u rate %u dev %u", f.n, f.rate, f.dev);
    for (unsigned k = 0; k < 12 && k < f.n; k++) {
        uint8_t rv = 0;
        for (int b = 0; b < 8; b++) if (want[k] >> b & 1) rv |= (uint8_t)(0x80 >> b);
        CHECK(f.bytes[k] == rv, "packet byte %u", k);
    }
    /* Manchester doubles the stream; polarity 0: a 1 is 10, so 0xAA -> 0x99 0x99 (MSB first) */
    img[RFC_MDMCFG2] = 0x1A;
    r = rfc_build(img, 2440, p3, 3, 3, 0, 0, &f);
    CHECK(r == RFC_OK && f.n == 24 && f.bytes[0] == 0x99, "manchester n %u b0 %02x", f.n, f.bytes[0]);

    /* refusals */
    img[RFC_MDMCFG2] = 0x32;          /* ASK/OOK */
    CHECK(rfc_build(img, 2440, p3, 3, 3, 0, 0, &f) == RFC_R_MOD, "ook");
    img[RFC_MDMCFG2] = 0x02;          /* 2-FSK: sent as GFSK */
    CHECK(rfc_build(img, 2440, p3, 3, 3, 0, 0, &f) == RFC_OK && f.approx, "2fsk");
    img[RFC_MDMCFG2] = 0x12;
    set_freq(img, 2440.5e6);
    CHECK(rfc_build(img, 2440, p3, 3, 3, 0, 0, &f) == RFC_R_FREQ, "half MHz");
    set_freq(img, 2400e6);
    CHECK(rfc_build(img, 2440, p3, 3, 3, 0, 0, &f) == RFC_R_WINDOW, "window");
    set_freq(img, 2484e6);
    CHECK(rfc_build(img, 2460, p3, 3, 3, 0, 0, &f) == RFC_R_BAND, "band");
    set_freq(img, 2440e6);
    img[RFC_MDMCFG4] = 0x0C;          /* ~125 kbaud */
    CHECK(rfc_build(img, 2440, p3, 3, 3, 0, 0, &f) == RFC_R_RATE, "rate");
    img[RFC_MDMCFG4] = 0x0D;
    img[RFC_MDMCFG1] = 0xA2;
    CHECK(rfc_build(img, 2440, p3, 3, 3, 0, 0, &f) == RFC_R_FEC, "fec");
    img[RFC_MDMCFG1] = 0x22;
    uint8_t big[200] = {0};
    CHECK(rfc_build(img, 2440, big, 200, 200, 0, 0, &f) == RFC_R_BIG, "big");
    /* repeat in fixed length: data + (data[offset:]) x repeat */
    img[RFC_PKTCTRL0] = 0x00; img[RFC_MDMCFG2] = 0x10;
    static const uint8_t rp[4] = {0x12, 0x34, 0x56, 0x78};
    r = rfc_build(img, 2440, rp, 4, 4, 2, 2, &f);
    CHECK(r == RFC_OK && f.n == 8, "repeat n %u (%s)", f.n, rfc_reason_name(r));
    CHECK(rfc_build(img, 2440, rp, 4, 4, 0xFFFF, 0, &f) == RFC_R_REPEAT, "forever");
    /* air time: 250 kbit/s, 128 bytes = 4.1 ms > 2.5 ms */
    uint8_t alt[128];
    memset(alt, 0x55, sizeof alt);
    CHECK(rfc_build(img, 2440, alt, 128, 128, 0, 0, &f) == RFC_R_AIRTIME, "airtime");
    /* length 0: first byte is the length; fixed mode skips it */
    static const uint8_t l0[4] = {3, 0x41, 0x42, 0x43};
    r = rfc_build(img, 2440, l0, 4, 0, 0, 0, &f);
    CHECK(r == RFC_OK && f.n == 3, "len0 fixed n %u", f.n);

    /* ---- receive: the receiver's words for the image */
    struct rfc_rx x;
    remote_like(img);
    CHECK(rfc_rx_config(img, 2440, &x) == RFC_R_SYNC, "rx without a sync word");
    img[RFC_MDMCFG2] = 0x13;          /* GFSK, 30 of 32 sync bits */
    img[RFC_SYNC1] = 0xD3; img[RFC_SYNC0] = 0x91;
    img[RFC_PKTCTRL0] = 0x45;         /* whitening, CRC, variable length */
    img[RFC_PKTLEN] = 60;
    set_freq(img, 2441.5e6);
    r = rfc_rx_config(img, 2440, &x);
    /* 1.5 MHz above the LO at 60 MS/s: 2^32 / 40 = 107374182 a sample (FREQ's step is 366 Hz) */
    uint32_t inc = (x.words[0] & 0xFFFF) | (x.words[1] & 0xFFFF) << 16;
    CHECK(r == RFC_OK && x.hz > 1499800 && x.hz < 1500200 && inc > 107374182u - 15000u && inc < 107374182u + 15000u, "rx inc %u hz %d", inc, x.hz);
    /* D3 91 D3 91, the first bit on air (D3's bit 7) in bit 0: CB 89 CB 89 from the low byte */
    CHECK((x.words[2] & 0xFFFFF) == 0x89CB && (x.words[3] & 0xFFFFF) == 0x89CB, "rx sync %x %x", x.words[2], x.words[3]);
    CHECK((x.words[4] & 0xFFFFF) == (0x108u | 0x00Fu << 9) && (x.words[5] & 0xFFFFF) == 63 && (x.words[6] & 0xFFFFF) == 0x2FF, "rx framing");
    /* on, ratio code 6 (2 MS/s), a byte's bit 7 first, variable, midpoints (1 Mbit/s) */
    CHECK(x.words[7] == ((uint32_t)RFC_RX_OP << 24 | 1u | 6u << 4 | 1u << 11 | 1u << 13) && x.variable && x.crc, "rx control %x", x.words[7]);
    for (int k = 0; k < 8; k++) CHECK(x.words[k] >> 24 == RFC_RX_OP && ((x.words[k] >> 20) & 15) == (unsigned)((k + 1) & 7), "rx word %d", k);
    img[RFC_MDMCFG2] = 0x12;          /* 16 sync bits */
    img[RFC_PKTCTRL0] = 0x00;         /* fixed, no CRC, no whitening */
    img[RFC_MDMCFG4] = 0x0D;          /* 250 kbit/s (DRATE_E 13, M 85: 249.8 k) */
    set_freq(img, 2415e6);
    r = rfc_rx_config(img, 2440, &x);
    CHECK(r == RFC_OK && (x.words[2] & 0xFFFFF) == 0x89CB && (x.words[3] & 0xFFFFF) == 0 && !x.variable && !x.crc && x.len == 60, "rx 16-bit sync");
    CHECK((x.words[7] & 0xFFFFF) == (1u | 10u << 4 | 1u << 11 | 1u << 12 | 1u << 14) && (x.words[4] & 0xFFFFF) == 0 && (x.words[5] & 0xFFFFF) == 60, "rx fixed %x", x.words[7]);
    inc = (x.words[0] & 0xFFFF) | (x.words[1] & 0xFFFF) << 16;
    CHECK(x.hz < -24999000 && x.hz > -25001000 && (int32_t)inc < 0, "rx below the LO %d", x.hz);
    set_freq(img, 2470e6);
    CHECK(rfc_rx_config(img, 2440, &x) == RFC_R_WINDOW, "rx window");
    set_freq(img, 2415e6);
    img[RFC_MDMCFG4] = 0x0A;          /* 31 kbit/s */
    CHECK(rfc_rx_config(img, 2440, &x) == RFC_R_RATE, "rx rate");
    img[RFC_MDMCFG4] = 0x0D; img[RFC_MDMCFG2] = 0x32;   /* ASK/OOK */
    CHECK(rfc_rx_config(img, 2440, &x) == RFC_R_MOD, "rx modulation");
    /* strength: the register is 2 x (dBm + the offset), ending at 127 and -128 */
    CHECK((int8_t)rfc_rx_rssi(-60) == 2 * (RFC_RX_RSSI_OFFSET_DB - 60) && rfc_rx_rssi(0) == 127 && rfc_rx_rssi(-140) == 0x80, "rssi");
    uint8_t two[2];
    rfc_rx_status(-80, 1, two);
    CHECK(two[0] == (uint8_t)(2 * ((int)RFC_RX_RSSI_OFFSET_DB - 80)) && two[1] == 0x80, "status %02x %02x", two[0], two[1]);
    /* carrier sense: off by MDMCFG2 [2] = 0; on, the reset values are the radio's threshold; MAGN_TARGET and ABS_THR move it */
    rfc_image_reset(img);
    set_freq(img, 2441.5e6);
    img[RFC_MDMCFG4] = 0x0E; img[RFC_MDMCFG3] = 0x55; img[RFC_MDMCFG2] = 0x12;
    CHECK(rfc_rx_config(img, 2440, &x) == RFC_OK && !x.cs && x.append && x.rate == 2, "rx no carrier sense, status bytes by reset");
    img[RFC_MDMCFG2] = 0x16; img[RFC_PKTCTRL1] = 0;
    CHECK(rfc_rx_config(img, 2440, &x) == RFC_OK && x.cs && !x.append && x.cs_db == 0, "rx carrier sense %d", x.cs_db);
    img[RFC_AGCCTRL1] = 0x47; img[RFC_AGCCTRL2] = 0x07;                   /* +7 dB, target 42 dB: 16 dB up */
    CHECK(rfc_rx_config(img, 2440, &x) == RFC_OK && x.cs && x.cs_db == 16, "rx carrier sense up: %d", x.cs_db);
    img[RFC_AGCCTRL1] = 0x49; img[RFC_AGCCTRL2] = 0x00;                   /* -7 dB, target 24 dB: 16 dB down */
    CHECK(rfc_rx_config(img, 2440, &x) == RFC_OK && x.cs && x.cs_db == -16, "rx carrier sense down: %d", x.cs_db);
    img[RFC_AGCCTRL1] = 0x48;                                             /* -8: no absolute threshold */
    CHECK(rfc_rx_config(img, 2440, &x) == RFC_OK && !x.cs, "rx carrier sense without a threshold");

    printf("%s (%d failures)\n", fails ? "FAIL" : "ALL PASS", fails);
    return fails != 0;
}
