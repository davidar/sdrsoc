// SPDX-License-Identifier: MIT
module wake_check(input clk, external, timer, software, iack, dack,
                  input [31:0] idata, ddata,
                  output enter, parked, awake, enabled, global_en, pending, jump,
                  output [3:0] cause, output step_ok, retiring, wake,
                  output [31:0] pc, ins, output window, irq_ok, irq_case, arrival_ok);
  wire [31:0] instruction, dpc;
  wire valid, sleep, mem, mul, divop, csr, shift, rs1, rs2, dec;
  wire exception, available, dropped, stalled, fault, trap;
  VexRiscv_min_strict dut(
    .clk(clk), .reset(1'b0), .debugReset(1'b0), .externalResetVector(32'b0),
    .externalInterruptArray({31'b0,external}), .timerInterrupt(timer), .softwareInterrupt(software),
    .iBusWishbone_ACK(iack), .iBusWishbone_DAT_MISO(idata), .iBusWishbone_ERR(1'b0),
    .dBusWishbone_ACK(dack), .dBusWishbone_DAT_MISO(ddata), .dBusWishbone_ERR(1'b0),
    .debug_bus_cmd_valid(1'b0), .debug_bus_cmd_payload_wr(1'b0),
    .debug_bus_cmd_payload_address(8'b0), .debug_bus_cmd_payload_data(32'b0),
    .exception(exception),
    .valid(valid),
    .ins(ins),
    .sleep(sleep),
    .retiring(retiring),
    .pc(pc),
    .wake(wake),
    .mem(mem),
    .mul(mul),
    .divop(divop),
    .csr(csr),
    .shift(shift),
    .rs1(rs1),
    .rs2(rs2),
    .dec(dec),
    .instruction(instruction),
    .dpc(dpc),
    .enabled(enabled),
    .global_en(global_en),
    .pending(pending),
    .jump(jump),
    .cause(cause),
    .available(available),
    .dropped(dropped),
    .stalled(stalled),
    .fault(fault),
    .trap(trap));
  assign enter = dec && !exception && instruction == 32'h10500073;
  assign parked = valid && sleep && ins == 32'h10500073 &&
                  !(mem || mul || divop || csr || shift || rs1 || rs2);
  wire eligible = global_en && enabled && pending;
  assign window = eligible && available && !dropped && !stalled && !exception;
  reg first, second, due;
  always @(posedge clk) begin
    first <= external;
    second <= first;
    due <= window;
  end
  assign arrival_ok = second == pending;
  assign irq_case = due && eligible;
  assign irq_ok = !irq_case || (jump && cause == 11);
  reg entering, holding;
  reg [31:0] held_pc;
  reg [2:0] fired;
  always @(posedge clk) begin
    entering <= enter;
    holding <= parked && !retiring;
    held_pc <= enter ? dpc : pc;
    fired <= {fired[1:0], parked && retiring};
  end
  assign step_ok = (!(entering || holding) || (parked && pc == held_pc))
                && (!parked || retiring == wake);
  assign awake = |fired || (parked && retiring);
endmodule
