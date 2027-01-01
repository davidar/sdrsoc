// SPDX-License-Identifier: MIT
// One I/Q pair per two clocks. Command times and trace rows use pre-edge clocks.
#include "Vphy.h"
#include "Vphy_phy.h"
#include "Vphy_phy__02esoc.h"
#include "Vphy_VexRiscv_min_strict.h"
#include "Vphy_VexRiscv_min_strict_core.h"
#include "verilated.h"
#include <cstdint>
#include <cstdio>

int main(int argc, char **argv) {
    if (argc != 7) return 2;
    FILE *iq = fopen(argv[1], "rb"), *commands = fopen(argv[2], "r");
    FILE *trace = fopen(argv[3], "w"), *tx = fopen(argv[4], "wb");
    FILE *retired = fopen(argv[5], "wb");
    FILE *interrupts = fopen(argv[6], "w");
    unsigned previous_irq = ~0u;
    if (!interrupts || !retired || !iq || !commands || !trace || !tx) return 3;
    VerilatedContext ctx;
    Vphy t(&ctx);
    unsigned c = 0, when, word, previous = ~0u;
    int rc = fscanf(commands, "%u %u", &when, &word);
    int16_t pair[2];
    t.otr_flags2 = 0;
    while (true) {
        t.rst = c < 8;
        t.stb_in = !t.rst && (c % 2 == 0);
        if (t.stb_in) {
            auto n = fread(pair, sizeof(int16_t), 2, iq);
            if (!n && feof(iq)) break;
            if (n != 2) return 4;
            t.i_in = pair[0] & 4095;
            t.q_in = pair[1] & 4095;
        }
        t.cmd_stb = rc == 2 && c == when;
        if (t.cmd_stb) {
            t.cmd = word;
            rc = fscanf(commands, "%u %u", &when, &word);
            if (rc == 2 && when <= c) return 5;
        }
        t.clk = 0; t.eval();
        if (t.cmd_stb && !t.cmd_ready) return 6;
        const auto *soc = t.phy->soc;
        const auto *core = soc->cpu->core;
        // A sparse level trace. Keep consecutive trap requests individually.
        unsigned irq = soc->__PVT__srxf__DOT__r_rdy
            | ((soc->__PVT__irq_en >> 18 & 1) << 1)
            | (soc->__PVT__meip << 2)
            | (core->__PVT__CsrPlugin_mip_MEIP << 3)
            | (core->__PVT__CsrPlugin_mie_MEIE << 4)
            | (core->__PVT__CsrPlugin_mstatus_MIE << 5)
            | ((core->lastStageIsValid && core->lastStageInstruction == 0x10500073) << 6)
            | (core->__PVT__execute_CsrPlugin_wfiWake << 7)
            | (core->CsrPlugin_interruptJump << 8);
        if (previous_irq != irq || core->CsrPlugin_interruptJump) {
            if (fprintf(interrupts, "%u %u %u\n", c, irq,
                        core->CsrPlugin_interruptJump ? core->CsrPlugin_interrupt_code : 0) < 0) return 10;
            previous_irq = irq;
        }
        if (t.running && !t.rst && core->lastStageIsFiring) {
            uint32_t rd = core->lastStageRegFileWrite_valid ? core->lastStageRegFileWrite_payload_address : 0;
            uint32_t row[5] = {c, core->lastStagePc, core->lastStageInstruction, rd,
                               rd ? core->lastStageRegFileWrite_payload_data : 0};
            if (fwrite(row, sizeof(row), 1, retired) != 1) return 9;
        }
        unsigned state = 2*t.rst + t.running;
        if (state != previous || t.pkt_stb || t.probe_accept || t.probe_read || t.cmd_stb ||
            t.probe_put || t.probe_ready || t.probe_level || t.probe_pop || t.probe_take || t.probe_cpu) {
            // Schema 2. No host RAM window accesses in this configuration.
            fprintf(trace, "%u %u %u 0 0 0 0 0 0 0 %u %u %u %u %u %u %u %u %u %u %u %u %u %u %u %u %u %u\n",
                    c, t.rst, t.running, t.cmd_stb, t.probe_put, t.probe_data, t.probe_level, t.probe_pop,
                    t.probe_head, t.probe_take, t.probe_cpu, t.passed, t.probe_ready, t.merged, t.cmd,
                    t.probe_accept, t.probe_read, t.probe_hci, t.probe_spinel, t.pkt_stb, t.pkt);
            previous = state;
        }
        if (t.tx_stb && t.tx_active) {
            int32_t sample[3] = {int32_t(c), int32_t(t.tx_i ^ 2048) - 2048, int32_t(t.tx_q ^ 2048) - 2048};
            if (fwrite(sample, sizeof(sample), 1, tx) != 1) return 7;
        }
        t.clk = 1; t.eval();
        ++c;
    }
    t.final();
    if (rc != EOF || ferror(commands) || ferror(iq) || ferror(trace)) return 8;
    fprintf(trace, "end %u\n", c);
    return fclose(trace) || fclose(tx) || fclose(retired) || fclose(interrupts);
}
