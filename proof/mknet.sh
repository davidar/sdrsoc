#!/bin/sh
# SPDX-License-Identifier: MIT
# The core as one circuit with its internal wires as outputs, in BTOR2: sh mknet.sh CORE.v OUTDIR
set -e
here=$(cd "$(dirname "$0")" && pwd); mkdir -p "$2"
W="execute_arbitration_isFiring execute_arbitration_isStuck execute_arbitration_removeIt decode_arbitration_isFiring decode_LEGAL_INSTRUCTION CsrPlugin_jumpInterface_valid IBusSimplePlugin_jump_pcLoad_valid CsrPlugin_interruptJump CsrPlugin_interrupt_code BranchPlugin_jumpInterface_valid IBusSimplePlugin_jump_pcLoad_payload lastStageRegFileWrite_valid lastStageRegFileWrite_payload_address lastStageRegFileWrite_payload_data CsrPlugin_pipelineLiberator_active IBusSimplePlugin_externalFlush IBusSimplePlugin_decompressor_output_valid IBusSimplePlugin_decompressor_raw IBusSimplePlugin_decompressor_decompressed IBusSimplePlugin_decompressor_input_ready IBusSimplePlugin_decompressor_input_valid IBusSimplePlugin_iBusRsp_output_payload_rsp_inst execute_SRC1 execute_SRC2"
exp=$(for w in $W; do printf 'w:core.%s ' $w; done)
# a register with two drivers is no circuit, and Yosys would keep one of them: an error here
"${YOSYS:-yosys}" -q -e 'multiple conflicting drivers' -w 'is used but has no driver' -l "$2/y.log" -p "read_verilog $1 $here/wrap.v; hierarchy -top top; proc -norom; flatten; check; expose $exp; setundef -anyseq; opt -full -nodffe -nosdff; opt_clean -purge; memory_collect; memory_map; opt -full -nodffe -nosdff; opt_clean -purge; async2sync; dffunmap; opt -fast -nodffe -nosdff; dffunmap; opt_clean -purge; tee -o $2/stat.txt stat; write_btor -s $2/net.btor; write_verilog -noattr $2/net.v"
