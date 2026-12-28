#!/bin/sh
# SPDX-License-Identifier: MIT
# Negative controls for prove.sh: sh controls.sh GOOD OUT   (GOOD: the OUT of a good run of prove.sh; one line per control; ~40 s each)
# ONLY=<regular expression> runs those whose names match; SHARD=i/n every n-th of them, from the i-th (0/n to n-1/n).
# Each is something broken on purpose; `refused` is what should come out, except for the two marked ACCEPTED. Exit status 0: all came out as
# they should.
# net: the core's Verilog broken; the certificates are searched again, so a refusal is the solver's counterexample.
# spec: the model broken; the netlist and its certificates are those of GOOD, so a refusal is AnTT's.
# stale: one node of GOOD's circuit broken and its certificates kept: AnTT must refuse those that rest on it.
set -u
here=$(cd "$(dirname "$0")" && pwd); good=$(cd "$1" && pwd); mkdir -p "$2"; out=$(cd "$2" && pwd)
. "$here/env.sh"; [ -f "$good/proved.txt" ] || { echo "$good: not a finished run of prove.sh" >&2; exit 2; }
V=$good/core.v; bad=0; only=${ONLY:-.}; SHARD=${SHARD:-0/1}; seen=0; ran=0
mine() { echo "$1" | grep -qE "$only" || return 1; seen=$((seen + 1)); [ $(((seen - 1) % ${SHARD#*/})) = "${SHARD%/*}" ] || return 1; ran=$((ran + 1)); }
say() { printf '%-22s %-9s %s\n' "$1" "$2" "$3"; }
broken() { sed "$2" "$V" > "$out/$1.v"; ! cmp -s "$out/$1.v" "$V" || { say "$1" ERROR "the mutation changed nothing"; exit 2; }; sh "$here/mknet.sh" "$out/$1.v" "$out/$1.net" > /dev/null; }
net() {  # name, sed script, what is broken, [passes]
  mine "$1" || return 0; broken "$1" "$2"
  r=$(python3 "$here/prove.py" "$out/$1.net/net.btor" "$out/$1.proj" --search 2>&1); f=$(echo "$r" | grep 'NOT PROVED' | sed 's/:.*//' | tr '\n' ' ')
  if [ -n "$f" ]; then k=refused; elif echo "$r" | grep -q ' 0 not proved'; then k=ACCEPTED; else k=ERROR; f=$(echo "$r" | tail -1); fi
  [ "$k" = "${4:-refused}" ] || bad=$((bad + 1)); say "$1" "$k" "$3; false: $(echo "$f" | cut -c1-150)"; rm -rf "$out/$1.proj" "$out/$1.v"; }
spec() {  # name, sed script, what is broken, [the file: Rv32, or Bus, what a load or store looks like on the pins]
  F=${4:-Rv32}
  mine "$1" || return 0; p=$out/$1.proj; rm -rf "$p"; mkdir -p "$p/src"; cp "$good/proj/antt-project.json" "$p/"; cp "$good"/proj/src/*.antt "$p/src/"
  sed -i "$2" "$p/src/$F.antt"; ! cmp -s "$p/src/$F.antt" "$good/proj/src/$F.antt" || { say "$1" ERROR "the mutation changed nothing"; exit 2; }
  cp -r "$good/cache" "$p/cache"
  r=$(cd "$p"; ANTT_CACHE_DIR=$p/cache "$ANTT" check $opts src 2>&1); c=$?
  f=$(echo "$r" | grep -oE 'src/[A-Za-z0-9_]*\.antt:[0-9]+:[0-9]+: [A-Za-z]+: (in )?.[a-z0-9A-Z_-]*' | grep -v 'note\|warning\|DependsOn' | sed 's/^src.//; s/:[0-9]*:[0-9]*: / /' | sort -u | tr '\n' ' ' | cut -c1-160)
  if [ $c != 0 ] && echo "$r" | grep -q 'TypeMismatch\|NoProofFound\|TacticRefused'; then k=refused; elif [ $c = 0 ]; then k=ACCEPTED; else k=ERROR; fi
  [ $k = refused ] || bad=$((bad + 1)); say "$1" $k "$3; first: $f"; rm -rf "$p"; }

# hazards, and what execute keeps of decode
net hazard-rs1     '/HazardSimplePlugin_addr0Match) begin/,/end/s/1.b1/1'"'"'b0/' "a write of the clock before is not waited for (rs1)"
net hazard-rs2     's/addr1Match = (HazardSimplePlugin_writeBackBuffer_payload_address == execute_INSTRUCTION\[24 : 20\])/addr1Match = (HazardSimplePlugin_writeBackBuffer_payload_address == execute_INSTRUCTION[19 : 15])/' "rs2 compared with the wrong field"
net hazard-buffer  's/HazardSimplePlugin_writeBackBuffer_valid <= HazardSimplePlugin_writeBackWrites_valid/HazardSimplePlugin_writeBackBuffer_valid <= HazardSimplePlugin_writeBackWrites_valid \&\& execute_INSTRUCTION[7]/' "writes to even registers are not remembered"
net control-held   's/^    if(when_Pipeline_l124_5) begin/    if(when_Pipeline_l124_5 || execute_LightShifterPlugin_isActive) begin/' "a control bit follows decode while a shift runs"
net control-ir     's/^    if(when_Pipeline_l124_1) begin/    if(when_Pipeline_l124_1 || execute_LightShifterPlugin_isActive) begin/' "the instruction word follows decode while a shift runs"
net control-swap   's/decode_to_execute_SRC_USE_SUB_LESS <= decode_SRC_USE_SUB_LESS/decode_to_execute_SRC_USE_SUB_LESS <= decode_SRC_LESS_UNSIGNED/' "a control bit taken from the wrong decoder output"
# the arithmetic
net alu-xor        's/execute_IntAluPlugin_bitwise = (execute_SRC1 ^ execute_SRC2)/execute_IntAluPlugin_bitwise = (execute_SRC1 | execute_SRC2)/' "xor is or"
net shift-count    's/execute_LightShifterPlugin_amplitude - 5.h01/execute_LightShifterPlugin_amplitude - 5'"'"'h02/' "two places counted for one"
net shift-word     's/execute_LightShifterPlugin_isActive ? execute_LightShifterPlugin_shiftReg : execute_SRC1/execute_LightShifterPlugin_isActive ? execute_LightShifterPlugin_shiftReg : execute_SRC2/' "a shift starts from the other operand"
# fetch, compressed, pc, exceptions, interrupts
net expand-andi    's/_zz_IBusSimplePlugin_decompressor_decompressed_24 = 3.b111/_zz_IBusSimplePlugin_decompressor_decompressed_24 = 3'"'"'b110/' "c.andi stands for ori"
net pc-held        's/^    if(when_Pipeline_l124) begin/    if(when_Pipeline_l124 || execute_LightShifterPlugin_isActive) begin/' "execute's pc follows decode while a shift runs"
net int-mepc       's/^            CsrPlugin_mepc_base <= (execute_PC/            CsrPlugin_mepc_base <= (IBusSimplePlugin_fetchPc_pcReg/' "an interrupt saves fetch's pc"
net int-mie        's/^              CsrPlugin_mstatus_MIE <= 1.b0;/              CsrPlugin_mstatus_MIE <= 1'"'"'b1;/' "an interrupt leaves interrupts on"
net int-off        's/when_CsrPlugin_l1304 = (CsrPlugin_mstatus_MIE ||/when_CsrPlugin_l1304 = (CsrPlugin_mstatus_MPIE ||/' "interrupts are let through by MPIE"
net int-mask       's/(CsrPlugin_mip_MTIP && CsrPlugin_mie_MTIE)/(CsrPlugin_mip_MTIP \&\& CsrPlugin_mie_MEIE)/' "the timer interrupt is let through by the external one's bit"
net exc-decode     's/decodeExceptionPort_valid = (decode_arbitration_isValid \&\& (! decode_LEGAL_INSTRUCTION))/decodeExceptionPort_valid = decode_arbitration_isValid/' "every instruction is illegal"
# mcycle and minstret, which only an instruction on them is excused from
net cnt-spill      's/^    if(execute_CsrPlugin_csr_832) begin/    if(execute_CsrPlugin_csr_832 || execute_CsrPlugin_csr_2816) begin/' "a write of mcycle lands in mscratch too"
net cnt-page       's/execute_CsrPlugin_csr_2944 <= (decode_INSTRUCTION\[31 : 20\] == 12.hb80)/execute_CsrPlugin_csr_2944 <= (decode_INSTRUCTION[31 : 20] == 12'"'"'hb83)/' "mcycleh stands at mhpmcounter3h's number"
net same-count     's/CsrPlugin_mcycle + 64.h0000000000000001/CsrPlugin_mcycle + 64'"'"'h0000000000000002/' "mcycle counts two for one: no theorem speaks of it, so it must pass" ACCEPTED
spec spec-count    's/elem (csr w) (2816 ∷ 2818 ∷ 2944 ∷ 2946 ∷ \[\])/elem (csr w) (2816 ∷ 2818 ∷ 2944 ∷ [])/' "a read of minstreth is not excused"
# upper immediates, jumps, branches
net jump-base      's/((execute_BRANCH_CTRL == BranchCtrlEnum_JALR) ? execute_RS1 : execute_PC)/((execute_BRANCH_CTRL == BranchCtrlEnum_JAL) ? execute_RS1 : execute_PC)/' "jal starts from the register, jalr from the pc"
net jump-stays     's/BranchPlugin_jumpInterface_valid = ((execute_arbitration_isValid \&\& execute_BRANCH_DO)/BranchPlugin_jumpInterface_valid = ((execute_arbitration_isValid \&\& execute_BRANCH_DO \&\& !execute_INSTRUCTION[2])/' "jumps do not jump, branches do"
net branch-bge     "/3'b101 : begin/,/end/s/_zz_execute_BRANCH_DO = (! execute_SRC_LESS)/_zz_execute_BRANCH_DO = execute_SRC_LESS/" "bge branches as blt"
net branch-offset  's/{execute_INSTRUCTION\[31\],execute_INSTRUCTION\[7\]},execute_INSTRUCTION\[30 : 25\]/{execute_INSTRUCTION[31],execute_INSTRUCTION[8]},execute_INSTRUCTION[30 : 25]/' "a branch offset takes bit 8 for bit 7"
# mret, wfi, CSR instructions
net csr-mpie       's/CsrPlugin_mstatus_MPIE <= CsrPlugin_csrMapping_writeDataSignal\[7\]/CsrPlugin_mstatus_MPIE <= CsrPlugin_csrMapping_writeDataSignal[3]/' "a write of mstatus puts bit 3 into MPIE"
net csr-old        's/execute_CsrPlugin_readToWriteData \& (~ execute_SRC1)/execute_CsrPlugin_readToWriteData \& execute_SRC1/' "csrrc keeps the bits it should clear"
net csr-mepc       's/readDataInit_5\[31 : 1\] = CsrPlugin_mepc_base/readDataInit_5[31 : 1] = {CsrPlugin_mepc_base[30:1],1'"'"'b0}/' "mepc reads with bit 1 cleared"
net mret-mpie      's/CsrPlugin_mstatus_MPIE <= 1.b1;/CsrPlugin_mstatus_MPIE <= CsrPlugin_mstatus_MPIE;/' "mret leaves MPIE"
# traps
net trap-mepc      's/^            CsrPlugin_mepc_base <= (execute_PC/            CsrPlugin_mepc_base <= (decode_PC/' "an exception saves decode's pc"
net trap-align     '/assign execute_ALIGNEMENT_FAULT/s/payload_address\[0 : 0\]/payload_address[1 : 1]/' "a halfword is checked by address bit 1"
net trap-ecall     '/when_CsrPlugin_l1563) begin/,/endcase/s/payload_code = 4.b1011/payload_code = 4'"'"'b1000/' "ecall traps with user mode's cause"
net trap-store     's/(execute_MEMORY_STORE ? 3.b110 : 3.b100)/(execute_MEMORY_STORE ? 3'"'"'b100 : 3'"'"'b110)/' "a misaligned store traps with a load's cause"
net trap-dropped   's/^      DBusSimplePlugin_memoryExceptionPort_payload_code = {1.d0/      DBusSimplePlugin_memoryExceptionPort_payload_code = {1'"'"'d1/' "a misaligned access sets the cause's top bit"
# loads and stores
net ld-sign        's/_zz_execute_DBusSimplePlugin_rspFormated = (execute_DBusSimplePlugin_rspShifted\[7\]/_zz_execute_DBusSimplePlugin_rspFormated = (execute_DBusSimplePlugin_rspShifted[6]/' "a signed byte takes its sign from bit 6"
net ld-stolen      's/dBus_rsp_ready = ((dBus_cmd_halfPipe_valid \&\& (! dBusWishbone_WE))/dBus_rsp_ready = ((dBus_cmd_halfPipe_valid)/;/assign when_DBusSimplePlugin_l490 = /s/ || (! _zz_dBus_cmd_valid)//;/assign when_DBusSimplePlugin_l436 = /s/(execute_arbitration_isValid \&\& execute_MEMORY_ENABLE)/(execute_arbitration_isValid \&\& execute_MEMORY_STORE)/' "a load takes a store's answer for its own: all three guards against it gone"
net st-wait        '/assign when_DBusSimplePlugin_l436 = /s/ \&\& (! dBus_cmd_ready)/ \&\& 1'"'"'b0/' "a store does not wait for the bus"
net ld-again       's/^        _zz_dBus_cmd_valid <= 1.b1;/        _zz_dBus_cmd_valid <= 1'"'"'b0;/' "a load forgets that it has asked"
net st-lanes       's/dBusWishbone_SEL = (_zz_dBusWishbone_SEL <<< dBus_cmd_halfPipe_payload_address\[1 : 0\])/dBusWishbone_SEL = _zz_dBusWishbone_SEL/' "stores always use the low byte lanes"
net st-half        's/_zz_dBus_cmd_payload_data = {execute_RS2\[15 : 0\],execute_RS2\[15 : 0\]}/_zz_dBus_cmd_payload_data = execute_RS2[31 : 0]/' "sh puts the register's upper half on the upper lanes"
net st-lost        's/^    if(dBus_cmd_ready) begin/    if(dBus_cmd_ready || dBus_cmd_valid) begin/' "a request on the bus is overwritten by the next"
# must pass: no difference in what the core does, or no claim about it
net same-stray      's/dBus_rsp_ready = ((dBus_cmd_halfPipe_valid \&\& (! dBusWishbone_WE))/dBus_rsp_ready = ((dBus_cmd_halfPipe_valid)/' "a load does not look whether the answer is to a write (two other guards see to it)" ACCEPTED
# multiplication and division; interrupts; what the theorem leaves out
net mul-skip       's/execute_MulDivIterativePlugin_rs2 >>> 1)/execute_MulDivIterativePlugin_rs2 >>> 2)/' "the multiplier skips digits"
net mul-short      's/mul_counter_willOverflowIfInc = (execute_MulDivIterativePlugin_mul_counter_value == 6.h20)/mul_counter_willOverflowIfInc = (execute_MulDivIterativePlugin_mul_counter_value == 6'"'"'h1f)/' "a product after 31 places"
net mul-sign       's/_rs2 = (execute_RS2\[31\] && execute_IS_RS2_SIGNED)/_rs2 = execute_RS2[31]/' "mulhu takes its second operand as signed"
net div-zero       's/(execute_RS2 == 32.h00000000) && execute_IS_RS2_SIGNED/(execute_RS2 == 32'"'"'h00000001) \&\& execute_IS_RS2_SIGNED/' "a negative number divided by 0 gives 1"
net int-order      '/CsrPlugin_interrupt_code = 4.bxxxx/,/4.b1011/s/if(when_CsrPlugin_l1310_2)/if(when_CsrPlugin_l1310_2 \&\& (! when_CsrPlugin_l1310_1))/' "the software interrupt goes before the external one"
net int-late       '1,/if(CsrPlugin_pipelineLiberator_active) begin/s/if(CsrPlugin_pipelineLiberator_active) begin/if(CsrPlugin_pipelineLiberator_active \&\& execute_arbitration_isValid) begin/' "an interrupt does not hold back what follows into an empty execute"
spec spec-div-0    's/(cond (eqb b 0) (W - 1) (a \/ b))/(cond (eqb b 0) 0 (a \/ b))/' "divu by 0 gives 0"
spec spec-rem      's/let r = mag a % mag b in cond (bit a 31)/let r = mag a % mag b in cond (bit b 31)/' "a remainder has the sign of the divisor"
spec spec-mulhsu   's/long true a \* long false b/long false a * long true b/' "mulhsu takes the other operand as signed"
spec spec-order    's/(cond (c.meie && bit up 11) 11 (cond (c.msie && bit up 3) 3/(cond (c.msie \&\& bit up 3) 3 (cond (c.meie \&\& bit up 11) 11/' "software before external"
spec spec-defined  's/^defined m c = not (unspecified (m (c.pc \/ 2))) && /defined m c = /' "the theorem without the exclusion of encodings that mean nothing"

spec spec-xor      's/(bit_xor a b)/(bit_or a b)/' "xor is or"
spec spec-sltu     's/(b2n (ltb a b))/(b2n (ltb b a))/' "sltu the other way"
spec spec-sra      's/(inv (inv a \/ 2 ^ s)) (a \/ 2 ^ s))/(a \/ 2 ^ s) (a \/ 2 ^ s))/' "sra shifts in zeros"
spec spec-x0       's/eqb i r \&\& not (eqb r 0)/eqb i r/' "x0 can be written"
spec spec-imm      's/^imm_i w = sx 12 (field w 20 12)/imm_i w = field w 20 12/' "immediates are not signed"
spec spec-mul      's/(eqb (f7 w) 0 || (eqb (f7 w) 32 \&\& (eqb/(eqb (f7 w) 0 || eqb (f7 w) 1 || (eqb (f7 w) 32 \&\& (eqb/' "mul counts as arithmetic"
spec spec-link     's/(goto (set c (rd w) on) ((c.pc + imm_j w) % W))/(goto (set c (rd w) c.pc) ((c.pc + imm_j w) % W))/' "jal links to itself"
spec spec-jalr     's/imm_i w) % W \/ 2 \* 2)/imm_i w) % W)/' "jalr keeps bit 0"
spec spec-bge      's/cond (eqb k 5) (not (ltb (flip a) (flip b)))/cond (eqb k 5) (ltb (flip b) (flip a))/' "bge without equality"
spec spec-imm-b    's/2 ^ 11 \* field w 7 1/2 ^ 10 * field w 7 1/' "a branch offset's bit in the wrong place"
spec spec-auipc    's/(to ((c.pc + imm_u w) % W))/(to ((on + imm_u w) % W))/' "auipc counts from the next instruction"
spec spec-mret     's/mie = c.mpie; mpie = true/mie = true; mpie = true/' "mret turns interrupts on, whatever MPIE is"
spec spec-csrrc    's/(bit_and old (inv v))/(bit_and old v)/' "csrrc keeps what it should clear"
spec spec-uimm     's/v : ℕ = cond (bit w 14) (rs1 w) a in/v : ℕ = a in/' "csrrwi takes the register"
spec spec-mtvec    's/mtvec = v \/ 4 \* 4/mtvec = v/' "mtvec keeps its low bits"
spec spec-ecall    's/(eqb i.0 ECALL) 11/(eqb i.0 ECALL) 8/' "ecall's cause is user mode's"
spec spec-align    's/\(misaligned c w = .*\)% 2 ^ (f3 w % 4)/\1% 2 ^ (f3 w % 2)/' "a word is aligned at every address"
spec spec-trap-pc  's/mepc = c.pc \/ 2 \* 2; mcause/mepc = c.pc \/ 4 * 4; mcause/' "a trap saves the pc rounded to a word"
spec spec-reserved 's/ || eqb h 32770$//' "c.jr of x0 is no reserved encoding"
spec spec-lhu      's/^      ld \/ 2 ^ (8 \* (a % 4)) % 2 ^ 16))))/      sx 16 (ld \/ 2 ^ (8 * (a % 4)) % 2 ^ 16)))))/' "lhu is signed"
spec spec-lb       's/(cond (eqb k 0) (sx 8 (ld \/ 2 ^ (8 \* (a % 4))/(cond (eqb k 0) (sx 8 (ld \/ 2 ^ (8 * (a % 2))/;s/^    cond (eqb k 0) (sx 8 (ld \/ 2 ^ (8 \* (a % 4))/    cond (eqb k 0) (sx 8 (ld \/ 2 ^ (8 * (a % 2))/' "lb looks at two of the four bytes"
spec spec-imm-s    's/^imm_s w = sx 12 (field w 7 5/imm_s w = sx 12 (field w 20 5/' "a store's offset is taken from a load's place"
spec spec-act      's/(store (eaddr c w) (2 ^ f3 w)/(store (eaddr c w) 4/' "every store is a word"
spec bus-lanes     's/lanes = (2 ^ n - 1) \* 2 ^ (a % 4)/lanes = 2 ^ n - 1/' "stores always use the low byte lanes" Bus
spec bus-reads     's/lanes = 15; bytes = 0 } ∷ \[\]$/lanes = (2 ^ n - 1) * 2 ^ (a % 4); bytes = 0 } ∷ []/' "loads read only their own bytes" Bus
spec spec-cli      's/(cond (eqb k 10) (i_type i6 0 0 r7 19)/(cond (eqb k 10) (i_type i6 r7 0 r7 19)/' "c.li adds to rd"
spec spec-half     's/m ((pc \/ 2 + 1) % 2 ^ 31), 4)/m (pc \/ 2), 4)/' "the second half is the first again"
spec spec-len      's/(expand h, 2)$/(expand h, 4)/' "compressed instructions are 4 bytes long"
spec spec-int-mpie 's/mcause = cause; mpie = c.mie; mie = false/mcause = cause; mpie = c.mpie; mie = false/' "an interrupt keeps MPIE"
spec spec-int-vec  's/pc = c.mtvec; mepc = c.pc/pc = c.mepc; mepc = c.pc/' "an interrupt goes to mepc"

stale() {  # name, sed script for the generated circuit, what is broken
  mine "$1" || return 0; p=$out/$1.proj; rm -rf "$p"; mkdir -p "$p/src"; cp "$good/proj/antt-project.json" "$p/"; cp "$good"/proj/src/*.antt "$p/src/"
  sed -i "$2" "$p/src/Net.antt"; ! cmp -s "$p/src/Net.antt" "$good/proj/src/Net.antt" || { say "$1" ERROR "the mutation changed nothing"; exit 2; }
  r=$(cd "$p"; export ANTT_CACHE_DIR="$p/cache"; "$ANTT" check $opts src/Clauses.antt > /dev/null 2>&1
    # refused: AnTT says so. Anything else that goes wrong (memory, say) is an error of the control
    ls src/G_*.antt src/Steps.antt | xargs -P ${JOBS:-4} -I{} sh -c "$ANTT check $opts {} > {}.txt 2>&1 || { grep -q 'TypeMismatch\|NoProofFound\|TacticRefused' {}.txt || printf ERROR:; basename {} .antt; }" | sort | tr '\n' ' ')
  if echo "$r" | grep -q ERROR; then k=ERROR; elif [ -n "$r" ]; then k=refused; else k=ACCEPTED; fi; [ $k = refused ] || bad=$((bad + 1)); say "$1" $k "$3; refused: $(echo $r | wc -w) of the $(ls "$good"/proj/src/G_*.antt | wc -l) certificates and Steps: $(echo "$r" | cut -c1-120)"; rm -rf "$p"; }
stale stale-xor    's/bxor 32 /bor 32 /' "one node of the circuit, the exclusive or"
K=$(grep '^k_HazardSimplePlugin_writeBackBuffer_valid =' "$good/proj/src/Net.antt" | sed 's/.*= //')
stale stale-reg    "s/{ k = $K; nx = [0-9]*/{ k = $K; nx = 2/" "the hazard register's next value"
echo "$ran of 84 run, $bad not as expected"; [ $bad = 0 ] && [ $ran != 0 ]
