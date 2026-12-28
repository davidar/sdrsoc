
// The Soc's core port list around a core without the interrupt array and the debug plugin.
module @V@ (
  input wire clk, input wire reset, input wire debugReset, input wire [31:0] externalResetVector,
  input wire timerInterrupt, input wire softwareInterrupt, input wire [31:0] externalInterruptArray,
  output wire iBusWishbone_CYC, output wire iBusWishbone_STB, input wire iBusWishbone_ACK,
  output wire [29:0] iBusWishbone_ADR, input wire [31:0] iBusWishbone_DAT_MISO, input wire iBusWishbone_ERR,
  output wire dBusWishbone_CYC, output wire dBusWishbone_STB, input wire dBusWishbone_ACK, output wire dBusWishbone_WE,
  output wire [29:0] dBusWishbone_ADR, input wire [31:0] dBusWishbone_DAT_MISO, output wire [31:0] dBusWishbone_DAT_MOSI,
  output wire [3:0] dBusWishbone_SEL, input wire dBusWishbone_ERR,
  input wire debug_bus_cmd_valid, output wire debug_bus_cmd_ready, input wire debug_bus_cmd_payload_wr,
  input wire [7:0] debug_bus_cmd_payload_address, input wire [31:0] debug_bus_cmd_payload_data,
  output wire [31:0] debug_bus_rsp_data, output wire debug_resetOut, output wire halted);
  assign debug_bus_cmd_ready = 1'b1, debug_bus_rsp_data = 32'd0, debug_resetOut = 1'b0, halted = 1'b0;
  reg ext; always @(posedge clk) ext <= reset ? 1'b0 : |externalInterruptArray;   // registered as in the array plugin
  @V@_core core (.clk(clk), .reset(reset), .externalResetVector(externalResetVector), .timerInterrupt(timerInterrupt),
    .externalInterrupt(ext), .softwareInterrupt(softwareInterrupt),
    .iBusWishbone_CYC(iBusWishbone_CYC), .iBusWishbone_STB(iBusWishbone_STB), .iBusWishbone_ACK(iBusWishbone_ACK),
    .iBusWishbone_WE(), .iBusWishbone_ADR(iBusWishbone_ADR), .iBusWishbone_DAT_MISO(iBusWishbone_DAT_MISO),
    .iBusWishbone_DAT_MOSI(), .iBusWishbone_SEL(), .iBusWishbone_ERR(iBusWishbone_ERR), .iBusWishbone_CTI(), .iBusWishbone_BTE(),
    .dBusWishbone_CYC(dBusWishbone_CYC), .dBusWishbone_STB(dBusWishbone_STB), .dBusWishbone_ACK(dBusWishbone_ACK),
    .dBusWishbone_WE(dBusWishbone_WE), .dBusWishbone_ADR(dBusWishbone_ADR), .dBusWishbone_DAT_MISO(dBusWishbone_DAT_MISO),
    .dBusWishbone_DAT_MOSI(dBusWishbone_DAT_MOSI), .dBusWishbone_SEL(dBusWishbone_SEL), .dBusWishbone_ERR(dBusWishbone_ERR),
    .dBusWishbone_CTI(), .dBusWishbone_BTE());
endmodule
