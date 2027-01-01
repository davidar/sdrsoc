// SPDX-License-Identifier: MIT
// Check arbitrary adjacent clocks, with the CPU and consumers replaced by
// unconstrained pins. A beat starts only outside the ACK phase.
module rules(input clk, reset, cyc, stb, we, input [29:0] adr, input [31:0] data,
             input [2:0] take, output ok, base_ok, valid_count, output [2:0] put, space, output ack);
  wire [6:0] level;
  wire readable;
  wire [8:0] mb, spinel;
  soc dut(.clk(clk), .rst(1'b0), .core_rst(1'b0), .soc_rst(reset),
          .dbus_cyc(cyc), .dbus_stb(stb), .dbus_we(we), .dbus_adr(adr),
          .dbus_dat_w(data), .dbus_ack(ack),
          .cmdf_r_en(take[0]), .txf_r_en(take[1]), .stxf_r_en(take[2]),
          .cmdf_w_en(put[0]), .txf_w_en(put[1]), .stxf_w_en(put[2]),
          .cmdf_w_rdy(space[0]), .txf_w_rdy(space[1]), .stxf_w_rdy(space[2]),
          .cmdf_level(level), .cpu_rdy(readable),
          .txf_w_port__data(mb), .stxf_w_port__data(spinel));

  wire issue = cyc && stb && !ack;
  // All upper-half bus aliases select by the low 16 byte-address bits.
  wire [15:0] offset = {adr[13:0], 2'b00};
  wire [2:0] selected = {offset == 16'h9208 || offset == 16'h9210,
                         offset == 16'h2008 || offset == 16'h2010,
                         offset == 16'h3000};
  wire [2:0] request = {3{issue && adr[29] && we}} & selected;
  wire blocked = |(request & ~space);
  wire [8:0] expected = offset[4] ? 9'h100 : {1'b0, data[7:0]};
  wire enqueue_ok = put == (request & space)
                 && (!put[1] || mb == expected) && (!put[2] || spinel == expected);
  reg next_ack;
  reg [2:0] must_open;
  reg legal;
  reg [6:0] next_level;
  always @(posedge clk) begin
    next_ack <= issue && !blocked;
    // Both buffered and unbuffered FIFOs must offer a slot after a
    // consumer request without a concurrent write. An open slot persists.
    must_open <= (space | take) & ~put;
    legal <= level <= 64;
    next_level <= level + put[0] - (take[0] && readable);
  end
  assign valid_count = level <= 64;
  assign base_ok = level == 0;
  assign ok = enqueue_ok && ack == next_ack && (must_open & ~space & {2'b11, legal}) == 0
           && readable == (level != 0) && space[0] == (level != 64)
           && (!legal || (level == next_level && level <= 64));
endmodule
