// SPDX-License-Identifier: MIT
// The core as generated, and one register that says a clock has passed.
module top (input clk, input reset, input [31:0] resetvec, input tirq, input eirq, input sirq,
  input iack, input [31:0] idat, input ierr, input dack, input [31:0] ddat, input derr,
  output icyc, output [29:0] iadr, output dcyc, output dwe, output [29:0] dadr, output [31:0] ddatw, output [3:0] dsel);
  reg started = 1'b0; always @(posedge clk) started <= 1'b1;
  VexRiscv core (.clk(clk), .reset(reset), .externalResetVector(resetvec), .timerInterrupt(tirq), .externalInterrupt(eirq), .softwareInterrupt(sirq),
    .iBusWishbone_CYC(icyc), .iBusWishbone_STB(), .iBusWishbone_ACK(iack), .iBusWishbone_WE(), .iBusWishbone_ADR(iadr), .iBusWishbone_DAT_MISO(idat),
    .iBusWishbone_DAT_MOSI(), .iBusWishbone_SEL(), .iBusWishbone_ERR(ierr), .iBusWishbone_CTI(), .iBusWishbone_BTE(),
    .dBusWishbone_CYC(dcyc), .dBusWishbone_STB(), .dBusWishbone_ACK(dack), .dBusWishbone_WE(dwe), .dBusWishbone_ADR(dadr),
    .dBusWishbone_DAT_MISO(ddat), .dBusWishbone_DAT_MOSI(ddatw), .dBusWishbone_SEL(dsel), .dBusWishbone_ERR(derr), .dBusWishbone_CTI(), .dBusWishbone_BTE());
  (* keep *) wire unused = started;
endmodule
