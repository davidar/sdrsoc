// SPDX-License-Identifier: MIT
// Induction over arbitrary pairs of consecutive clocks. For each CSMA state,
// rank counts the remaining worst-case clocks including later attempts.
// Start establishes the bound. Every step either finishes or decreases it.
module top(input clk, input go, go_direct, tx_start, tx_done, input rx_busy, input cca_cs, input cca_ed,
           input [7:0] energy, cca_thresh, output ok);
  `include "states.vh"
  wire [3:0] state, be;
  wire [4:0] nb;
  wire [7:0] r;
  wire [13:0] t;
  wire [9:0] pre;
  wire [23:0] res;
  wire seen, pending, tx_req, res_stb;
`ifdef BUSY
  wire busy=1, cs=1;
`else
  wire busy=rx_busy, cs=cca_cs;
`endif
  mac dut(.clk(clk),.rst(1'b0),.go(go),.go_direct(go_direct),.max_backoffs(4'd4),
          .min_be(4'd3),.max_be(4'd5),.cca_ed(cca_ed),.cca_cs(cs),
          .cca_thresh(cca_thresh),.energy(energy),.rx_busy(busy),
          .dbg_state(state),.be(be),.nb(nb),.r(r),.t(t),.pre(pre),.seen(seen),
          .pending(pending),.res_stb(res_stb),.res(res),.tx_req(tx_req),
          .tx_start(tx_start),.tx_done(tx_done),.ack_wait(8'b0),
          .wr_en(1'b0),.wr_addr(8'b0),.wr_data(8'b0),.rx_eof(1'b0),
          .rx_crc_ok(1'b0),.rx_ftype(3'b0),.rx_seq(8'b0),.rx_fp(1'b0));
  reg [31:0] later, max_r, expected_be, rank;
  reg valid;
  wire [31:0] left = t == 0 ? 0 : (t-1)*960 + pre + 1;
  always @* begin
    case(nb)
      `include "bound.vh"
      default: begin later=0; max_r=0; expected_be=0; end
    endcase
    valid = nb <= 4 && be == expected_be && pending;
    rank = 0;
    case(state)
      LOAD: rank = later + 5 + 16*960 + max_r*38400;
      LOAD2: begin rank = later + 4 + 16*960 + r*38400; valid = valid && r<=max_r; end
      BACKOFF: begin rank = later + 3 + 16*960 + left; valid = valid && pre<960 && t<=40*max_r; end
      CCA: begin rank = later + 2 + left; valid = valid && pre<960 && t<=16;
`ifdef BUSY
        valid = valid && (seen || t!=0);
`endif
      end
      DECIDE: begin rank = later + 1;
`ifdef BUSY
        valid = valid && seen;
`endif
      end
      default: valid=0;
    endcase
  end
  reg started, checking, waiting, granted;
  reg [31:0] previous;
  always @(posedge clk) begin
    started <= state==IDLE && go;
    checking <= valid;
    waiting <= state==REQ && !tx_start;
    granted <= state==REQ && tx_start;
    previous <= rank;
  end
  wire failed = state==IDLE && !pending && res_stb && res[23:16]==8'd2;
`ifdef BUSY
  wire finished = failed;
`else
  wire finished = failed || (state==REQ && tx_req);
`endif
  assign ok = (!started || (valid && rank<=LIMIT)) &&
              (!checking || (previous>0 && (finished || (valid && rank<previous)))) &&
              (!waiting || (state==REQ && pending && tx_req)) &&
              (!granted || (state==TX && pending));
endmodule
