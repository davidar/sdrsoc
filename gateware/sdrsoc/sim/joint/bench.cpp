// SPDX-License-Identifier: MIT
// Event-stepped harness (bench.py, which also defines the OP_*): Python feeds stimuli and asks to run; the harness runs the
// Verilated `top` until the asked clock or a sync event, printing what the SoC sends. Line protocol on stdin / stdout:
//   p AT KIND A B    stimulus at clock AT (kinds in bench.py KINDS; at most one per clock, in AT order, FIFO on ties)
//   r UNTIL          run; stops early after a clock with a sync event (BLE_AT, BLE_CTL, GO, GO_RAW, end of a mailbox packet,
//                    an answered RAM read)
//   q                quit
// out: C cyc now word (merged command), W cyc now word (packet word), X data (RAM read), G (refused GO); then "= cyc now".
// The monitor lines of the core ($display, bench.py MON) come in between, in order.
#include "Vtop.h"
#include "verilated.h"
#include <cstdint>
#include <cstdio>
#include <deque>
struct St { uint64_t at; unsigned kind; uint32_t a, b; };
int main(int argc, char **argv)
{
    VerilatedContext ctx;
    ctx.commandArgs(argc, argv);
    Vtop t(&ctx);
    FILE *trace = argc == 2 ? fopen(argv[1], "w") : nullptr;
    if (argc == 2 && !trace) { perror(argv[1]); return 1; }
    unsigned prev = ~0u;
    std::deque<St> q;
    uint64_t cyc = 0;
    static char line[256], obuf[1 << 16];
    setvbuf(stdout, obuf, _IOFBF, sizeof obuf);
    t.clk = 0; t.rst = 1; t.eval();
    auto step = [&]() -> bool {
        bool sync = false;
        t.host_stb = 0; t.b_sof = 0; t.b_stb = 0; t.b_eof = 0; t.z_sof = 0; t.z_stb = 0; t.z_eof = 0; t.z_ack_cap = 0;
        t.ll_stb = 0; t.mac_stb = 0; t.xb_req = 0;
        t.rst = cyc < 8;
        if (!q.empty() && q.front().at <= cyc && cyc >= 10) {
            St s = q.front(); q.pop_front();
            switch (s.kind) {
            case 1: t.host_cmd = s.a; t.host_stb = 1; break;
            case 2: t.b_pos = s.a; t.b_rssi = s.b; t.b_sof = 1; break;
            case 3: t.b_pos = s.a; t.b_data = s.b; t.b_stb = 1; break;
            case 4: t.b_pos = s.a; t.b_crc = s.b; t.b_eof = 1; break;
            case 5: t.z_slot = s.a; t.z_rssi = s.b; t.z_sof = 1; break;
            case 6: t.z_slot = s.a; t.z_data = s.b; t.z_stb = 1; break;
            case 7: t.z_slot = s.a; t.z_crc = s.b & 1; t.z_ar = (s.b >> 1) & 1; t.z_eof = 1; break;
            case 8: t.z_ack_slot = s.a; t.z_ack_fp = s.b; t.z_ack_cap = 1; break;
            case 9: t.ll_word = s.a; t.ll_stb = 1; break;
            case 10: t.mac_word = s.a; t.mac_stb = 1; break;
            case 11: t.buf_idle = s.a & 1; t.buf_active = (s.a >> 1) & 1; t.lo_away_hw = (s.a >> 2) & 1; t.tx_active = (s.a >> 3) & 1; break;
            case 12: t.z_energy = s.a; break;                    // every slot reads this code
            case 13: t.flags2 = s.a; break;
            case 14: t.rx_gain = s.a; break;
            case 15: t.xb_addr = s.a; t.xb_we = 0; t.xb_dbg = 0; t.xb_sel = 15; t.xb_req = 1; break;
            case 16: t.xb_addr = s.a; t.xb_wdata = s.b; t.xb_we = 1; t.xb_dbg = 0; t.xb_sel = 15; t.xb_req = 1; break;
            case 17: t.xb_addr = s.a; t.xb_we = 0; t.xb_dbg = 1; t.xb_sel = 15; t.xb_req = 1; break;
            }
        }
        t.clk = 0; t.eval();                 // outputs belong to this clock's state AND inputs: read them before the edge
        uint64_t c = cyc++;
        if (trace) {
            // Sparse pre-edge samples. Reset and run persist between rows. Pulses do not.
            unsigned state = t.rst * 2 + t.run;
            if (state != prev || t.valid || t.probe_accept || t.probe_read || t.xb_req || t.xb_ack || t.xb_err ||
                (t.run && (t.host_stb || t.probe_put || t.probe_ready || t.probe_level || t.probe_pop || t.probe_take || t.probe_cpu))) {
                fprintf(trace, "%llu %u %u %u %u %u %u %u %u %u %u %u %u %u %u %u %u %u %u %u %u %u %u %u %u %u %u %u\n",
                        (unsigned long long)c, t.rst, t.run, t.xb_req, t.xb_dbg, t.xb_we, t.xb_addr,
                        t.xb_ack, t.xb_err, t.xb_rdata, t.host_stb, t.probe_put, t.probe_data,
                        t.probe_level, t.probe_pop, t.probe_head, t.probe_take, t.probe_cpu, t.cmd_out_stb, t.probe_ready, t.cmd_out,
                        t.host_cmd, t.probe_accept, t.probe_read, t.probe_hci, t.probe_spinel, t.valid, t.word);
                prev = state;
            }
        }
        if (t.cmd_out_stb) {
            unsigned op = t.cmd_out >> 24;
            if (op != OP_MAILBOX && op != OP_LOAD && op != OP_RCP_MAILBOX) printf("C %llu %u %08x\n", (unsigned long long)c, t.now, t.cmd_out);
            if (op == OP_BLE_AT || op == OP_BLE_CTL || op == OP_GO || op == OP_GO_RAW) sync = true;
        }
        if (t.valid) {
            printf("W %llu %u %08x\n", (unsigned long long)c, t.now, t.word);
            if (((t.word >> 24) & 3) != 1) sync = true;
        }
        if (t.otr_refused_go) printf("G %llu\n", (unsigned long long)c);
        if (t.xb_ack) { printf("X %08x\n", t.xb_rdata); sync = true; }
        if (t.xb_err) { printf("X err\n"); sync = true; }
        t.clk = 1; t.eval();
        return sync;
    };
    while (fgets(line, sizeof line, stdin)) {
        unsigned long long at; unsigned k, a, b;
        if (line[0] == 'p' && sscanf(line + 1, "%llu %u %u %u", &at, &k, &a, &b) == 4) {
            St s{at, k, a, b};
            auto it = q.end();
            while (it != q.begin() && (it - 1)->at > at) --it;
            q.insert(it, s);
        } else if (line[0] == 'r' && sscanf(line + 1, "%llu", &at) == 1) {
            while (cyc < at && !step()) ;
            printf("= %llu %u\n", (unsigned long long)cyc, t.now);
            fflush(stdout);
        } else if (line[0] == 'q') break;
    }
    if (trace) {
        fprintf(trace, "end %llu\n", (unsigned long long)cyc);
        if (fclose(trace)) return 1;
    }
    t.final();
    return 0;
}
