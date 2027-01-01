// SPDX-License-Identifier: MIT
// An arbitrary storage address identifies an entry even if two words agree.
module position(input clk, reset, wr, rd, input [31:0] payload, input [5:0] watch,
                output base_ok, step_ok);
  wire [31:0] cell_data, head;
  wire [5:0] produce, consume;
  wire [6:0] level;
  wire ready, valid;
  queue dut(.soc_clk(clk), .soc_rst(reset), .w_en(wr), .w_port__data(payload),
            .w_rdy(ready), .r_en(rd), .r_rdy(valid), .r_data(head),
            .level(level), .produce(produce), .consume(consume),
            .watch(watch), .watched(cell_data));
  wire [5:0] distance = watch - consume;
  wire [5:0] tail_offset = produce - consume;
  wire legal = level <= 64 && tail_offset == level[5:0];
  wire live = distance < level;
  wire pop = rd && valid;
  reg was_legal, inserted, survives;
  reg [5:0] old_watch, next_distance;
  reg [31:0] old_word, written;
  always @(posedge clk) begin
    was_legal <= legal;
    old_watch <= watch;
    inserted <= wr && ready && watch == produce;
    written <= payload;
    survives <= live && !(distance == 0 && pop);
    next_distance <= distance - pop;
    old_word <= cell_data;
  end
  assign base_ok = legal && level == 0;
  assign step_ok = (!legal || (valid == (level != 0) && ready == (level < 64)
                   && (!live || (valid && (distance != 0 || head == cell_data)))))
                && (!was_legal || (legal && (old_watch != watch ||
                   ((!inserted || (live && distance + 7'd1 == level && cell_data == written))
                   && (!survives || (live && distance == next_distance && cell_data == old_word))))));
endmodule
