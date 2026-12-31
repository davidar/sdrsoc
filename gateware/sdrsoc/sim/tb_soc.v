// SPDX-License-Identifier: MIT
// Around the Soc alone (soc_vsim.py): clock, reset, the radio's sample stamp (a strobe every second clock), host command words at the
// clocks given in at.hex / cmds.hex, and frames on the BLE receiver of position 12 (channel 38): FRAMES of them, from FRAME0 on, FRAME_EVERY
// clocks apart, each a start, the 10 bytes 0x41.. one per 96 clocks, and a good end. Runs for CYCLES clocks. Prints, each with its clock:
//   W packet word    C merged command word    E end of a received frame
// REPLY: also stands in for the radio's timed BLE transmitter. Every BLE_AT is answered with "sent" at its time (T) and "done" after the air
// time of the bytes pushed. REPLY_AFTER clocks after the first "done" the frame in reply.hex (REPLY_LEN bytes, one per 960 clocks = 8 us)
// starts (S) on the position of the last BLE_SET: a peer that answers an advertisement. REPLY_GAP: also after every later "done" that
// comes at least REPLY_GAP clocks after the previous reply.
// NET: the Soc with a network page (soc_vsim.py net_top). Its input stream comes from net.hex (64-bit words: [31:0] data, [32] last, [63:48] frame
// length), a frame every NET_EVERY clocks from NET0 until NET_UNTIL, over and over. N: a word that the page sends, and its last flag.
// The opcodes and numbers of the radio (`OP_*, `SRC_BLE, `BLE_SLOT0) come from fwradio.py.
// TRACE: D, every access on the core's data bus.
module tb;
  reg clk = 0, rst = 1; integer cyc = 0, ncmd = 0, k;
  reg [31:0] cmds [0:4095]; reg [31:0] at [0:4095];
  reg [31:0] host_cmd = 0; reg host_stb = 0;
  reg [23:0] now = 0; reg now_stb = 0;
  reg [28:0] rx_sof = 0, rx_stb = 0, rx_eof = 0, rx_crc = 0; reg [7:0] rx_data12 = 0;
  wire [31:0] word, cmd_out; wire valid, cmd_out_stb;
  reg [31:0] ll_word = 0; reg ll_stb = 0;
`ifdef CAPS
  // frames for the captures "aux" (position 1) and "small", 300 clocks after each BLE frame's start: a byte every 64 clocks, 12 of them
  reg [1:0] a_sof = 0, a_stb = 0, a_eof = 0; reg [7:0] a_data = 0; reg s_sof = 0, s_stb = 0, s_eof = 0;
`endif
  reg [28:0] l_sof = 0, l_stb = 0, l_eof = 0, l_crc = 0; reg [7:0] l_data = 0;
`ifdef REPLY
  reg [7:0] reply [0:63]; initial $readmemh("reply.hex", reply);
  reg [23:0] at_t = 0; reg at_armed = 0; integer pushed = 0, air = 0, done_at = -1, seq = 0, ll_q = 0, pos = 0;
  integer rep_t0 = -1, rel2, last_rep = -100000000; reg [31:0] llq [0:7];
  always @(posedge clk) begin
    ll_stb <= 0; l_sof <= 0; l_stb <= 0; l_eof <= 0; l_crc <= 0;
    if (cmd_out_stb) begin
      case (cmd_out[31:24])
        `OP_BLE_PUSH3: pushed = pushed + 3;
        `OP_BLE_PUSH1: pushed = pushed + 1;
        `OP_BLE_SET: pos = cmd_out[5:0] - `BLE_SLOT0;
        `OP_BLE_AT: begin at_t = cmd_out[23:0]; at_armed = 1; air = (1 + 4 + pushed + 3) * 8 * 60; pushed = 0; seq = seq + 1; end
      endcase
    end
    if (at_armed && now_stb && now == at_t) begin
      at_armed = 0; $display("T %0d %0d", cyc, at_t);
      llq[ll_q] = {`SRC_BLE, 2'd3, at_t}; llq[ll_q + 1] = {`SRC_BLE, 2'd2, 8'd0, seq[7:0], 8'd0}; ll_q = ll_q + 2;
      done_at = cyc + 2 * air;
    end
    if (cyc == done_at) begin
      llq[ll_q] = {`SRC_BLE, 2'd3, at_t}; llq[ll_q + 1] = {`SRC_BLE, 2'd2, 8'd7, seq[7:0], 8'd0}; ll_q = ll_q + 2;
`ifdef REPLY_GAP
      if (rep_t0 < 0 && cyc - last_rep >= `REPLY_GAP) begin rep_t0 = cyc + `REPLY_AFTER; last_rep = rep_t0; end
`else
      if (rep_t0 < 0) rep_t0 = cyc + `REPLY_AFTER;
`endif
    end
    if (ll_q > 0 && !ll_stb) begin
      ll_word <= llq[0]; ll_stb <= 1;
      for (k = 0; k < 7; k = k + 1) llq[k] = llq[k + 1];
      ll_q = ll_q - 1;
    end
    if (rep_t0 >= 0 && cyc >= rep_t0) begin
      rel2 = cyc - rep_t0;
      if (rel2 == 0) begin l_sof[pos] <= 1; $display("S %0d pos %0d", cyc, pos); end
      if (rel2 > 0 && rel2 <= 960 * `REPLY_LEN && rel2 % 960 == 0) begin l_stb[pos] <= 1; l_data <= reply[rel2 / 960 - 1]; end
      if (rel2 == 960 * (`REPLY_LEN + 3)) begin l_eof[pos] <= 1; l_crc[pos] <= 1; $display("E %0d", cyc);
`ifdef REPLY_GAP
        rep_t0 = -1;
`endif
      end
    end
  end
`endif
`ifdef NET
  reg [63:0] netw [0:16383]; integer np = 0, nn = 0, net_next = `NET0, nframes = 0; reg n_busy = 0;
  wire n_ready, n_ovalid, n_olast; wire [31:0] n_odata;
  initial begin for (k = 0; k < 16384; k = k + 1) netw[k] = 0; $readmemh("net.hex", netw);
    for (nn = 0; nn < 16384 && netw[nn][63:48] != 0; nn = nn + 1) ; end
  always @(posedge clk) begin
    if (!n_busy && nn > 0 && cyc >= net_next && cyc < `NET_UNTIL) n_busy <= 1;
    if (n_busy && n_ready) begin
      if (netw[np][32]) begin n_busy <= 0; net_next <= net_next + `NET_EVERY; nframes = nframes + 1; end
      np <= (np + 1 == nn) ? 0 : np + 1;
    end
    if (n_ovalid) $display("N %0d %08x %0d", cyc, n_odata, n_olast);
  end
`endif
  initial begin
    for (k = 0; k < 4096; k = k + 1) begin cmds[k] = 0; at[k] = 32'hFFFFFFFF; end
    $readmemh("cmds.hex", cmds); $readmemh("at.hex", at);
  end
  always #5 clk = ~clk;
  integer f, rel;
  always @(posedge clk) begin
    cyc <= cyc + 1;
    if (cyc == 5) rst <= 0;
    now_stb <= ~now_stb;
    if (rst) now <= 0; else if (now_stb) now <= now + 1;
    host_stb <= 0;
    if (at[ncmd] == cyc) begin host_cmd <= cmds[ncmd]; host_stb <= 1; ncmd <= ncmd + 1; end
    rx_sof <= 0; rx_stb <= 0; rx_eof <= 0; rx_crc <= 0;
    if (cyc >= `FRAME0) begin
      f = (cyc - `FRAME0) / `FRAME_EVERY; rel = (cyc - `FRAME0) % `FRAME_EVERY;
      if (f < `FRAMES) begin
        if (rel == 0) rx_sof[12] <= 1;
        if (rel > 0 && rel <= 960 && rel % 96 == 0) begin rx_stb[12] <= 1; rx_data12 <= 8'h40 + rel / 96; end
        if (rel == 1000) begin rx_eof[12] <= 1; rx_crc[12] <= 1; $display("E %0d", cyc); end
      end
    end
`ifdef CAPS
    a_sof <= 0; a_stb <= 0; a_eof <= 0; s_sof <= 0; s_stb <= 0; s_eof <= 0;
    if (cyc >= `FRAME0 + 300) begin
      f = (cyc - `FRAME0 - 300) / `FRAME_EVERY; rel = (cyc - `FRAME0 - 300) % `FRAME_EVERY;
      if (f < `FRAMES) begin
        if (rel == 0) begin a_sof[1] <= 1; s_sof <= 1; end
        if (rel > 0 && rel <= 768 && rel % 64 == 0) begin a_stb[1] <= 1; s_stb <= 1; a_data <= 8'h80 + rel / 64; end
        if (rel == 800) begin a_eof[1] <= 1; s_eof <= 1; end
      end
    end
`endif
    if (valid) $display("W %0d %08x", cyc, word);
    if (cmd_out_stb) $display("C %0d %08x", cyc, cmd_out);
`ifdef TRACE
    if (dut.dbus_cyc & dut.dbus_stb & dut.dbus_ack)
      $display("D %0d %08x %s %08x %08x", cyc, {dut.dbus_adr, 2'b00}, dut.dbus_we ? "W" : "R", dut.dbus_dat_w, dut.dbus_dat_r);
`endif
    if (cyc == `CYCLES) $finish;
  end
  soc dut (.clk(clk), .rst(rst), .host_cmd(host_cmd), .host_stb(host_stb), .cmd_out(cmd_out),
           .cmd_out_stb(cmd_out_stb), .now(now), .now_stb(now_stb), .adc_lsb(2'b01),
           .rx_sof(rx_sof | l_sof), .rx_stb(rx_stb | l_stb), .rx_eof(rx_eof | l_eof), .rx_crc(rx_crc | l_crc),
           .rx_data0(l_data), .rx_rssi0(16'h1234), .rx_data12(rx_data12 | l_data), .rx_rssi12(16'h1234), .ll_word(ll_word), .ll_stb(ll_stb),
           .irq(8'h00), .status(32'h0), .gpio_out(), .word(word), .valid(valid), .ready(1'b1), .run(), .halted()
`ifdef CAPS
           , .cap_aux_sof(a_sof), .cap_aux_stb(a_stb), .cap_aux_eof(a_eof), .cap_aux_crc(a_eof), .cap_aux_data0(8'h00), .cap_aux_data1(a_data),
           .cap_aux_rssi0(16'h0), .cap_aux_rssi1(16'h4321), .cap_small_sof(s_sof), .cap_small_stb(s_stb), .cap_small_eof(s_eof),
           .cap_small_crc(1'b0), .cap_small_data0(a_data), .cap_small_rssi0(16'h1)
`endif
`ifdef NET
           , .i_data(netw[np][31:0]), .i_last(netw[np][32]), .i_valid(n_busy), .i_ready(n_ready), .i_len(netw[np][63:48]),
           .o_data(n_odata), .o_last(n_olast), .o_valid(n_ovalid), .o_ready(1'b1)
`endif
           );
endmodule
