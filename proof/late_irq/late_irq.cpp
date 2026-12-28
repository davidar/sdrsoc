// SPDX-License-Identifier: MIT
// An interrupt line raised on every clock of a run, for each program of late_irq.py: is an interrupt ever taken that mstatus or mie, as the handler
// finds them, had turned off?   late_irq PROGRAMS [first clocks to skip]
#include <cstdio>
#include <cstdint>
#include <cstdlib>
#include <vector>
#include <map>
#include "Vcore.h"
#include "verilated.h"
struct Rng { uint32_t s; bool p(int pc) { s ^= s << 13; s ^= s >> 17; s ^= s << 5; return (int)(s % 100) < pc; } };
static uint32_t mem[16384];
struct Take { uint32_t st, ie, cause, epc; };
static Vcore *t;
// raise at clock `at` (never if < 0); the clocks the program took, or -1
static int run(const std::vector<uint32_t> &H, const std::vector<uint32_t> &P, int line, int wi, int wd, int at, std::vector<Take> &out) {
    for (auto &m : mem) m = 0;
    for (size_t i = 0; i < H.size(); i++) mem[0x100 / 4 + i] = H[i];
    for (size_t i = 0; i < P.size(); i++) mem[0x1000 / 4 + i] = P[i];
    Rng ri{12345}, rd{54321}; bool up = false; Take k{}; out.clear();
    t->externalResetVector = 0x1000; t->timerInterrupt = t->softwareInterrupt = 0; t->externalInterruptArray = 0;
    t->debug_bus_cmd_valid = 0; t->iBusWishbone_ERR = t->dBusWishbone_ERR = 0;
    for (int c = 0; c < 6000; c++) {
        t->reset = t->debugReset = c < 8; if (c == at) up = true;
        t->timerInterrupt = up && line == 0; t->softwareInterrupt = up && line == 1; t->externalInterruptArray = up && line == 2 ? 2 : 0;
        t->clk = 0; t->iBusWishbone_ACK = t->dBusWishbone_ACK = 0; t->eval();
        bool ia = c >= 8 && t->iBusWishbone_CYC && t->iBusWishbone_STB && ri.p(wi), da = c >= 8 && t->dBusWishbone_CYC && t->dBusWishbone_STB && rd.p(wd);
        uint32_t a = t->dBusWishbone_ADR << 2;
        if (ia) t->iBusWishbone_DAT_MISO = mem[t->iBusWishbone_ADR & 16383];
        if (da && !t->dBusWishbone_WE) t->dBusWishbone_DAT_MISO = a >> 28 ? 0 : mem[(a >> 2) & 16383];
        t->iBusWishbone_ACK = ia; t->dBusWishbone_ACK = da; t->eval();
        if (da && t->dBusWishbone_WE) {
            uint32_t v = t->dBusWishbone_DAT_MOSI;
            if (a >> 28 == 0) { for (int b = 0; b < 4; b++) if (t->dBusWishbone_SEL >> b & 1) { uint32_t m = 0xffu << 8 * b; mem[(a >> 2) & 16383] = (mem[(a >> 2) & 16383] & ~m) | (v & m); } }
            else switch (a & 0xff) {
                case 4: k.st = v; break; case 8: k.ie = v; break; case 12: k.cause = v; break;
                case 16: k.epc = v; out.push_back(k); break; case 20: up = false; break; case 24: return c;
            }
        }
        t->clk = 1; t->eval();
    }
    return -1;
}
int main(int argc, char **argv) {
    FILE *f = fopen(argv[1], "r"); t = new Vcore; int n, line, wi, wd, nh, np; long runs = 0, taken = 0, none = 0, hung = 0, late = 0, near = 0, traps = 0; std::map<long, long> dist, how;
    while (fscanf(f, "%d %d %d %d %d %d", &n, &line, &wi, &wd, &nh, &np) == 6) {
        uint32_t clears[3]; std::vector<uint32_t> H(nh), P(np); std::vector<Take> o;
        for (auto &c : clears) if (fscanf(f, "%x", &c) != 1) return 2;
        for (auto &w : H) if (fscanf(f, "%x", &w) != 1) return 2;
        for (auto &w : P) if (fscanf(f, "%x", &w) != 1) return 2;
        int len = run(H, P, line, wi, wd, -1, o); if (len < 0 || !o.empty()) { printf("program %d: %d clocks, %zu traps without an interrupt\n", n, len, o.size()); hung++; continue; }
        for (int at = 8; at < len; at++) {
            runs++; if (run(H, P, line, wi, wd, at, o) < 0) hung++;
            if (o.empty()) none++;
            for (auto &k : o) {
                if (!(k.cause >> 31)) { traps++; continue; }
                taken++; bool off = !(k.st >> 7 & 1) || !(k.ie >> (k.cause & 15) & 1);          // MPIE = what MIE was
                uint32_t last = 0; for (uint32_t c : clears) { if (k.epc == c) near++; if (k.epc > c) last = c; }
                if (off) { dist[(k.epc - last) / 4]++; how[P[(last - 0x1000) / 4]]++; }
                if (off) { if (!late++) printf("first: program %d, line %d raised at clock %d of %d: mstatus %x mie %x mcause %x mepc %x\n", n, line, at, len, k.st, k.ie, k.cause, k.epc); }
            }
        }
    }
    printf("%ld runs; %ld interrupts taken, %ld of them with the clearing instruction next; %ld runs took none; %ld hung; %ld exceptions\nTAKEN WHILE OFF: %ld\n", runs, taken, near, none, hung, traps, late);
    for (auto &d : dist) printf("  %ld instructions after the clearing one (it included): %ld\n", d.first, d.second);
    for (auto &d : how) printf("  cleared by %08lx: %ld\n", d.first, d.second);
}
