# SPDX-License-Identifier: MIT
# Used as a second makefile after firmware/Makefile.
.PHONY: trace
trace: $(GEN_H) $(OUT)/rv32-ot/include/syscfg/syscfg.h
	gcc -O1 -DSOC_NATIVE -DSOC_OTRCP $(CFLAGS_COMMON) $(INC) $(OT_INC) \
	  -I$(TRACE_DIR) -I$(OTRCP)/src -ffunction-sections -fdata-sections -Wl,--gc-sections \
	  $(EX)/../proof/handoff/trace.c $(EX)/src/rfcat_bits.c $(OUT)/hooks.c -o $(TRACE_DIR)/trace
