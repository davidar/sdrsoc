// SPDX-License-Identifier: MIT
// Stand-in for secworks' aes_decipher_block (not vendored): the SoC only encrypts (BLE uses AES forward-only:
// CCM, the e function, LE Encrypt). aes_core instantiates the decipher unconditionally and selects it when
// encdec = 0; aes.py ties encdec = 1, so these outputs are never selected. Same ports as upstream
// (secworks/aes src/rtl/aes_decipher_block.v at 953247a) so aes_core.v elaborates unmodified.
`default_nettype none
module aes_decipher_block(
    input wire            clk,
    input wire            reset_n,
    input wire            next,
    input wire            keylen,
    output wire [3 : 0]   round,
    input wire [127 : 0]  round_key,
    input wire [127 : 0]  block,
    output wire [127 : 0] new_block,
    output wire           ready
);
  assign round = 4'h0;
  assign new_block = 128'h0;
  assign ready = 1'b1;
endmodule
`default_nettype wire
