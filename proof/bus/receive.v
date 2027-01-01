// SPDX-License-Identifier: MIT
module receive(input clk, cyc, stb, we, ready, input [8:0] head,
               input [29:0] adr, input [31:0] data, output ok, ack, pop, meip, returned, output reg wake);
  wire [31:0] reply;
  wire [21:0] irq_en;
  soc dut(.clk(clk), .rst(1'b0), .core_rst(1'b0), .soc_rst(1'b0),
          .dbus_cyc(cyc), .dbus_stb(stb), .dbus_we(we), .dbus_adr(adr),
          .dbus_dat_w(data), .dbus_ack(ack), .dbus_dat_r(reply),
          .ready_rx(ready), .head_rx(head), .pop_rx(pop), .irq_en(irq_en), .meip(meip));
  wire read = cyc && stb && !ack && !we && adr[29] && adr[13:0] == (16'h9200 >> 2);
  reg previous;
  reg [9:0] expected;
  always @(posedge clk) begin
    previous <= read;
    expected <= {head[8],ready,head[7:0]};
    wake <= ready && irq_en[18];
  end
  assign returned = previous && ack && reply[8];
  assign ok = pop == (read && ready)
           && (!previous || (ack && !pop && reply == {22'b0,expected}))
           && (!wake || meip);
endmodule
