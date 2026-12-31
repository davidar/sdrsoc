# SPDX-License-Identifier: MIT
# Standalone build of the NimBLE controller for the SDR's soft RISC-V core (no newt). See README.md.
#   make native   host build with the simulated SoC (arch/native), to run the controller against an HCI host
#   make rv32     bare-metal RV32IMC image for the SoC (arch/rv32), sizes printed
#   make test     CCM cross-check against the `cryptography` package, software and AES-block (modelled) paths
#   make smoke    HCI smoke test of the native build (needs `make native` and the `cryptography` package), and LL
#                 privacy against injected advertising PDUs (test/privacy_smoke.py)
#   make silence-smoke  the 30 s host-silence timer (hci_mbox.c) on a 2 s native build
#   make rpa-bench  the resolving list on RV32IM (tools/rv32sim.py): checks and cycles per PDU (needs `make rv32`)
#   make txpwr-test  unit test of the per-connection transmit power policy (ble_phy.c with the LL stubbed)
#   make lonotice-test  the radio-away notice's rules (src/lonotice_rules.c: validation, window, clear_in, max_safe)
#   make enc-test  unit test of the driver's link-layer encryption (CCM in ble_phy_tx / rx_end, MIC failures, T_IFS timing)
#   make air-test  two native builds on a simulated air (test/airsim.py): a Bumble central connects to a Bumble
#                 peripheral on our controller (peripheral role, encryption, privacy, supervision; needs bumble), then
#                 link-layer encryption without pairing, key refresh, a MIC failure and the T_IFS budget of 251-byte
#                 encrypted frames both ways under the simulator's CPU-time cost model, once on the AesCcm engine and
#                 once on the C path (data length capped at 128), and on the C path with a slow AES block to check
#                 the empty-PDU fallback (test/enc_air.py; alone: make enc-air), then
#                 the radio-away notice (test/lonotice_air.py; alone: make lonotice-air)
#   make otrcp-libs  OpenThread's RCP libraries for rv32 and for the host (otrcp/CMakeLists.txt)
#   make native-otrcp  host build: NimBLE + OpenThread's RCP on the simulated SoC with an 802.15.4 model
#                 (Spinel on a pty or on stdio: arch/native/ieee802154_model.c); needs otrcp-libs
#   make rv32-otrcp  bare-metal image with NimBLE and OpenThread's RCP in one firmware, sizes printed
#   make otrcp-bench  the platform + OpenThread on RV32IM in the ISS (tools/rv32sim.py): cycles per path, the
#                 longest interrupts-masked window and the ISR length (what NimBLE's T_IFS path can wait behind), stack
# CFG: the syscfg overrides (default cfg/syscfg.yml); another file gives a variant build, e.g. for footprints
# NET_DEFS: e.g. -DSOC_NET_RA_PERIOD_US=5000 for a fixed short-period RA build (simulation; include/sdrsoc/ra_sched.h)
# HCI_DEFS: e.g. -DSOC_HCI_HOST_SILENCE_US=2000000 for a 2 s host-silence timer (tests; 0 = off; hci_mbox.c)
# SOC_FW_GIT: the tree's git describe, built into the firmware's id (vendor command 0xFFF3, hci_mbox.c)
# Board identity, all optional (the defaults carry none; a different value needs a fresh OUT):
#   PUBLIC_ADDR  public BD_ADDR at boot, a 48-bit number, e.g. 0x02AABBCCDDEE (default none: the host sets one with
#                vendor command 0xFFF0, hci_mbox.c)
#   NET_MAC      the SoC's Ethernet address, six bytes, e.g. 0x02,0x00,0x00,0x00,0x00,0x01 (net/soc_net.c)
#   NET_ULA      the /64 ULA prefix the RA sender advertises, eight bytes, e.g. 0xfd,0x12,0x34,0x56,0x78,0x9a,0,0
#   FW_TAG       the name at the start of the firmware's build id (default sdrsoc-ll)
# LWIP=1: the network presence on lwIP (net/net_lwip.c + net/soc_lwip.c in place of net/soc_net.c; RA content unchanged,
#   lwIP answers NS / echo for the ULA address, MLD, UDP). LWIP_SRC: the lwIP tree (default ext/lwip,
#   STABLE-2_2_1_RELEASE; BSD-3-Clause). MDNS=1 (with LWIP=1) adds lwIP's mDNS / DNS-SD responder: MDNS_HOST the host name
#   (default sdrsoc), MDNS_SERVICES "<service>.<_udp|_tcp>:<port> ..." (default none). The fabric must pass UDP 5353 to
#   ff02::fb to the core for queries to arrive (SocFrames' mDNS option). Default LWIP=0: today's firmware, unchanged.
#   TCP=1 (with LWIP=1) adds lwIP's TCP, two connections, and an echo service on port 7 to try it with. The fabric must
#   pass TCP for the board's addresses to the core. An experiment: what it does to the link layer's timing is not measured.
# RFCAT=1: an RfCat-protocol endpoint on UDP 5030 (RfCat messages, e.g. rflib with a UDP transport) and 5031 (bare
#   frames, e.g. GNU Radio's Socket PDU block) sending raw GFSK frames (src/rfcat_ep.c, src/rfcat_bits.c, net/soc_udp.c,
#   include/sdrsoc/rfcat.h). RFCAT_LO_MHZ: the transmitter's LO in MHz (default 2440; carriers are LO + whole MHz). The
#   fabric must pass the two ports to the core (SocFrames' rfcat option) and offer IO page 9 (the transmit-buffer owner
#   flag); `make rfcat-test` tests the frame builder on the host. Default RFCAT=0: today's firmware, unchanged.
# NIMBLE, OT_SRC and LWIP_SRC default to the pinned submodules under ext/ (git submodule update --init --recursive);
# another tree can be named instead. NIMBLE must carry the controller hooks (README.md). Build products go to OUT;
# delete it by hand to start over.
# EX = the firmware directory, from the Makefile's own path, so `make -f <path>/Makefile` works from anywhere.
EX            := $(patsubst %/,%,$(dir $(abspath $(lastword $(MAKEFILE_LIST)))))
NIMBLE        ?= $(EX)/ext/nimble
OUT           ?= $(EX)/build$(if $(filter sw,$(AES)),-sw,)
PYTHON        ?= python3
# The generated headers. PYTHON (3.11 or newer) needs the package systemrdl-compiler for them
GEN           := $(OUT)/gen
GEN_H         := $(GEN)/sdrsoc/regs_map.h $(GEN)/sdrsoc/rfcat_limits.h $(GEN)/otrcp_regs.h
GATEWARE      := $(EX)/../gateware
GEN_SRC       := $(EX)/otrcp/radio.toml $(EX)/src/rfcat.toml $(wildcard $(addprefix $(GATEWARE)/sdrsoc/,*.rdl fwheaders.py iface.py otrcp_regs.py regmap/*.py regmap/*.rdl))
GET_EXT       := git submodule update --init --recursive
# AES=hw: AES-128 primitive on the fabric's block (ccm_hw.c, SOC_AES_* registers; the native build models the
# registers with the software AES in arch/native/aes_model.c). AES=sw: table-driven software AES (aes128.c,
# ble_ccm.c), for a SoC without the block.
AES           ?= hw
# __FILE__ in assert messages is recorded relative to NIMBLE or to this directory, so the image does not depend on
# where the tree lives (the last matching map wins, so NIMBLE may be inside this directory).
PREFIX_MAP    ?= -fmacro-prefix-map=$(EX)/= -fmacro-prefix-map=$(NIMBLE)/=

DRV := $(EX)/ble/driver
TRN := $(EX)/ble/transport
NPL := $(EX)/npl/bare
NET := $(EX)/net

# sorted: make expands a wildcard in the locale's order, and the order of the objects is the order of the image
NIMBLE_SRC := $(sort $(wildcard $(NIMBLE)/nimble/controller/src/*.c)) \
	$(NIMBLE)/nimble/transport/src/transport.c \
	$(NIMBLE)/nimble/transport/common/hci_h4/src/hci_h4.c \
	$(addprefix $(NIMBLE)/porting/nimble/src/,endian.c mem.c os_mbuf.c os_mempool.c os_msys.c os_cputime.c)
LWIP          ?= 0
MDNS          ?= 0
TCP           ?= 0
LWIP_SRC      ?= $(EX)/ext/lwip
ifeq ($(LWIP),1)
NET_SRC       := $(NET)/soc_lwip.c $(NET)/net_lwip.c $(NET)/ra_sched.c
RV_STR_SRC    := $(NET)/soc_string.c
LWIP_CSRC     := $(addprefix core/,init.c def.c mem.c memp.c netif.c pbuf.c timeouts.c udp.c inet_chksum.c ip.c) \
	$(if $(filter 1,$(TCP)),$(addprefix core/,tcp.c tcp_in.c tcp_out.c)) \
	$(addprefix core/ipv6/,ethip6.c icmp6.c inet6.c ip6.c ip6_addr.c mld6.c nd6.c) netif/ethernet.c \
	$(if $(filter 1,$(MDNS)),apps/mdns/mdns.c apps/mdns/mdns_domain.c apps/mdns/mdns_out.c)
LWIP_INC      := -I$(NET)/lwip -I$(LWIP_SRC)/src/include
LWIP_DEFS     := $(if $(filter 1,$(TCP)),-DSOC_NET_TCP) $(if $(filter 1,$(MDNS)),-DSOC_NET_MDNS $(if $(MDNS_HOST),-DSOC_MDNS_HOST='"$(MDNS_HOST)"') \
	$(if $(MDNS_SERVICES),-DSOC_MDNS_SERVICES='"$(MDNS_SERVICES)"'))
else
NET_SRC       := $(NET)/soc_net.c $(NET)/ra_sched.c
endif
RFCAT         ?= 0
RFCAT_SRC     := $(if $(filter 1,$(RFCAT)),$(EX)/src/rfcat_ep.c $(EX)/src/rfcat_bits.c $(NET)/soc_udp.c)
RFCAT_DEFS    := $(if $(filter 1,$(RFCAT)),-DSOC_RFCAT $(if $(RFCAT_LO_MHZ),-DRFC_LO_MHZ=$(RFCAT_LO_MHZ)))
# the mDNS responder's deepest path (a probe tiebreak inside response handling) needs ~3.5 KB of stack on its own
comma         := ,
STACK_BYTES   ?= $(if $(filter 1,$(MDNS)),8192)
LDSTACK        = $(if $(STACK_BYTES),-Wl$(comma)--defsym=SOC_STACK_SIZE=$(STACK_BYTES))
# MDNS=1: lwIP's probes and announcements go through net_lwip.c's splitter (one record set per packet and per poll)
LDWRAP         = $(if $(filter 1,$(LWIP)),$(if $(filter 1,$(MDNS)),-Wl$(comma)--wrap=mdns_send_outpacket))
LWIP_OBJ       = $(patsubst %.c,$(OUT)/$(1)/obj/lwip/%.o,$(LWIP_CSRC))
# WDT_FEED=1: the core kicks the gateware's radio watchdog (SOC_X_SYS_WDT_FEED) from the LL's queue (src/soc_wdt.c;
# images whose watchdog the core may feed). Off (default): no source, no define, the firmware is byte-identical
WDT_SRC        = $(if $(filter 1,$(WDT_FEED)),$(EX)/src/soc_wdt.c)
WDT_DEFS       = $(if $(filter 1,$(WDT_FEED)),-DSOC_WDT_FEED)
# CORESTAT=1: core health counters and the panic record (include/sdrsoc/corestat.h, vendor command 0xFFF6). Off (default): not
# compiled in (the binary then differs from one without these sources in the line numbers of asserts only)
CS_SRC         = $(if $(filter 1,$(CORESTAT)),$(EX)/src/corestat.c)
CS_DEFS        = $(if $(filter 1,$(CORESTAT)),-DSOC_CORESTAT) $(if $(MBOX_CHUNK),-DSOC_MBOX_CHUNK=$(MBOX_CHUNK)) \
                 $(if $(TX_FIT),-DSOC_TX_FIT_US=$(word 1,$(TX_FIT)) -DSOC_TX_FIT_OCT_NS=$(word 2,$(TX_FIT))) $(if $(STAGE_FIT),-DSOC_STAGE_FIT_US=$(word 1,$(STAGE_FIT)) -DSOC_STAGE_FIT_OCT_NS=$(word 2,$(STAGE_FIT))) \
                 $(if $(filter 1 2,$(STAGE)),-DMYNEWT_VAL_BLE_PHY_TX_STAGE=$(STAGE)) $(if $(filter 1,$(PLAIN_FIT)),-DMYNEWT_VAL_BLE_PHY_ENC_TX_FIT=2)
STAGE_ARG      = $(if $(filter 1 2,$(STAGE)),--stage) $(if $(TX_FIT),--tx-fit $(TX_FIT))
# STAGE=1: the next encrypted data PDU is encrypted ahead and a received one decrypted after the reply is armed (ble_phy.c)
# STAGE=2: PDUs of links without encryption are copied out ahead too
# STAGE_FIT="<us> <ns per octet>": the same question about a prepared PDU, whose push alone is left (default 15 200). Too high: long PDUs never go out
# PLAIN_FIT=1: on links without encryption too, a PDU that would be late waits for an empty one, by TX_FIT's estimate less the CCM (needs STAGE=2)
# MBOX_CHUNK=<bytes>: HCI mailbox bytes moved per interrupt (ble/transport/src/hci_mbox.c); unset (default): no limit
OUR_SRC := $(NPL)/src/npl_bare.c $(EX)/src/soc_hal_timer.c $(DRV)/src/ble_phy.c $(DRV)/src/ble_hw.c $(DRV)/src/aes128.c \
	$(DRV)/src/ble_ccm.c $(DRV)/src/ccm_hw.c $(TRN)/src/hci_mbox.c $(NET_SRC) $(EX)/src/rxcal.c \
	$(EX)/src/lonotice.c $(EX)/src/lonotice_rules.c $(EX)/src/main.c $(WDT_SRC) $(CS_SRC) $(RFCAT_SRC)


INC = -I$(GEN) -I$(EX)/include -I$(EX)/otrcp/include -I$(DRV)/include -I$(NPL)/include -I$(DRV)/src -I$(OUT)/$(T)/include -I$(NIMBLE)/nimble/include \
	-I$(NIMBLE)/nimble/controller/include -I$(NIMBLE)/nimble/transport/include \
	-I$(NIMBLE)/nimble/transport/common/hci_h4/include -I$(NIMBLE)/porting/nimble/include
SOC_FW_GIT     ?= $(shell git -C $(EX) describe --always --dirty 2>/dev/null || echo nogit)
ID_DEFS        = $(if $(PUBLIC_ADDR),-DMYNEWT_VAL_BLE_LL_PUBLIC_DEV_ADDR=$(PUBLIC_ADDR))
ID_DEFS       += $(if $(NET_MAC),-DSOC_NET_MAC='$(NET_MAC)')
ID_DEFS       += $(if $(NET_ULA),-DSOC_NET_ULA_PREFIX='$(NET_ULA)')
ID_DEFS       += $(if $(FW_TAG),-DSOC_FW_TAG='"$(FW_TAG)"')
CFLAGS_COMMON = $(ID_DEFS) $(WDT_DEFS) $(SWACK_DEFS) $(CS_DEFS) $(RFCAT_DEFS) $(NET_DEFS) $(LWIP_INC) $(LWIP_DEFS) $(HCI_DEFS) -DSOC_FW_GIT='"$(SOC_FW_GIT)"' -DNIMBLE_CFG_CONTROLLER=1 -Wall -Wno-unused-function -Wno-unused-variable -Wno-unused-but-set-variable \
	-Wno-address-of-packed-member -std=gnu11 $(PREFIX_MAP)
ifeq ($(AES),hw)
CFLAGS_COMMON += -DSOC_AES_HW
endif

.PHONY: corestat-smoke rfcat-test swack-test lwip-host lwip-test lwip-bench native rv32 test smoke silence-smoke txpwr-test enc-test lonotice-test lonotice-air enc-air rpa-bench air-test check-nimble otrcp-libs native-otrcp rv32-otrcp check-ot otrcp-bench
check-nimble:
	@test -d $(NIMBLE)/nimble/controller/src || { echo "NIMBLE=$(NIMBLE) is not a mynewt-nimble tree: $(GET_EXT)"; exit 1; }
	@for o in BLE_LL_EXT_SCHED_BLOCK BLE_PHY_ENC_TX_FIT BLE_PHY_TX_STAGE; do grep -q "^    $$o:" $(NIMBLE)/nimble/controller/syscfg.yml || \
	  { echo "NIMBLE=$(NIMBLE) lacks the controller hook $$o (README.md)"; exit 1; }; done

SYSCFG_YMLS := $(DRV)/syscfg.yml $(TRN)/syscfg.yml
CFG ?= $(EX)/cfg/syscfg.yml
$(OUT)/%/include/syscfg/syscfg.h: $(CFG) $(EX)/tools/nimble_syscfg.py $(SYSCFG_YMLS)
	@mkdir -p $(OUT)/$*
	$(PYTHON) -I $(EX)/tools/nimble_syscfg.py $(NIMBLE) $(CFG) $@ $(SYSCFG_YMLS) > $(OUT)/$*.syscfg.txt

$(GEN)/%.h: $(GEN_SRC)
	PYTHONPATH=$(GATEWARE)$${PYTHONPATH:+:$$PYTHONPATH} $(PYTHON) -m sdrsoc.fwheaders $@

vpath %.c $(sort $(dir $(NIMBLE_SRC) $(OUR_SRC))) $(EX)/arch/native $(EX)/arch/rv32

# ---- native --------------------------------------------------------------------------------------------------
native: check-nimble $(OUT)/native/include/syscfg/syscfg.h
	@mkdir -p $(OUT)/native/obj
	$(MAKE) --no-print-directory -f $(EX)/Makefile T=native $(OUT)/native/sdrsoc-ll
NATIVE_OBJ = $(patsubst %.c,$(OUT)/native/obj/%.o,$(notdir $(NIMBLE_SRC) $(OUR_SRC) arch/native/sim.c arch/native/aes_model.c $(if $(filter 1,$(RFCAT)),arch/native/net_model.c)))
$(OUT)/native/obj/%.o: %.c $(OUT)/native/include/syscfg/syscfg.h $(GEN_H)
	gcc -O2 -g -DSOC_NATIVE $(CFLAGS_COMMON) $(INC) -c $< -o $@
$(OUT)/native/obj/lwip/%.o: $(LWIP_SRC)/src/%.c $(NET)/lwip/lwipopts.h
	@mkdir -p $(dir $@)
	gcc -O2 -g -DSOC_NATIVE $(CFLAGS_COMMON) -Wno-format -c $< -o $@
$(OUT)/native/sdrsoc-ll: $(NATIVE_OBJ) $(call LWIP_OBJ,native)
	gcc $(LDWRAP) -o $@ $^

# ---- rv32 ----------------------------------------------------------------------------------------------------
RV       = riscv64-unknown-elf-
RVARCH  ?= rv32imc_zicsr
# the toolchain has no rv32imc multilib; libgcc/picolibc are taken from rv32im (C only changes code size)
RVFLAGS  = -march=$(RVARCH) -mabi=ilp32 -Os -ffunction-sections -fdata-sections -specs=picolibc.specs
rv32: check-nimble $(OUT)/rv32/include/syscfg/syscfg.h
	@mkdir -p $(OUT)/rv32/obj
	$(MAKE) --no-print-directory -f $(EX)/Makefile T=rv32 $(OUT)/rv32/sdrsoc-ll.elf
RV_OBJ = $(patsubst %.c,$(OUT)/rv32/obj/%.o,$(notdir $(NIMBLE_SRC) $(OUR_SRC) $(RV_STR_SRC) arch/rv32/arch.c)) $(OUT)/rv32/obj/start.o \
	$(call LWIP_OBJ,rv32)
$(OUT)/rv32/obj/lwip/%.o: $(LWIP_SRC)/src/%.c $(NET)/lwip/lwipopts.h
	@mkdir -p $(dir $@)
	$(RV)gcc $(RVFLAGS) $(CFLAGS_COMMON) -c $< -o $@
$(OUT)/rv32/obj/%.o: %.c $(OUT)/rv32/include/syscfg/syscfg.h $(GEN_H)
	$(RV)gcc $(RVFLAGS) $(CFLAGS_COMMON) $(INC) -c $< -o $@
$(OUT)/rv32/obj/start.o: $(EX)/arch/rv32/start.S
	$(RV)gcc $(RVFLAGS) -c $< -o $@
$(OUT)/rv32/sdrsoc-ll.elf: $(RV_OBJ) $(EX)/arch/rv32/soc.ld
	$(RV)gcc -march=rv32im -mabi=ilp32 -specs=picolibc.specs -nostartfiles -Wl,--gc-sections -T $(EX)/arch/rv32/soc.ld \
	  -Wl,--defsym=vfprintf=__i_vfprintf $(LDSTACK) $(LDWRAP) -Wl,-Map,$(OUT)/rv32/sdrsoc-ll.map -o $@ $(RV_OBJ) -lc -lgcc
	$(RV)size $@
	$(RV)objcopy -O binary $@ $(OUT)/rv32/sdrsoc-ll.bin

$(if $(filter 1,$(LWIP)),$(if $(wildcard $(LWIP_SRC)/src/core/init.c),,$(error LWIP_SRC=$(LWIP_SRC) is not an lwIP tree: $(GET_EXT))))

# net_lwip.c alone on the host (test/lwip_host.c), and its vectors (test/lwip_test.py); LWIP=1 [MDNS=1]
lwip-host:
	@test "$(LWIP)" = 1 || { echo "lwip-host needs LWIP=1"; exit 1; }
	$(MAKE) --no-print-directory -f $(EX)/Makefile T=lwip-host $(OUT)/lwip-host/lwip_host
$(OUT)/lwip-host/obj/lwip/%.o: $(LWIP_SRC)/src/%.c $(NET)/lwip/lwipopts.h
	@mkdir -p $(dir $@)
	gcc -O1 -g -DSOC_NATIVE $(LWIP_INC) $(LWIP_DEFS) -c $< -o $@
$(OUT)/lwip-host/lwip_host: $(EX)/test/lwip_host.c $(NET)/net_lwip.c $(NET)/ra_sched.c $(call LWIP_OBJ,lwip-host)
	gcc -O1 -g -Wall -DSOC_NATIVE $(NET_DEFS) $(LWIP_INC) $(LWIP_DEFS) -I$(EX)/include $(LDWRAP) -o $@ $^
# cycles and stack per path on RV32IM in the ISS (test/lwip_bench.py); LWIP=1 MDNS=1
lwip-bench:
	@test "$(LWIP)" = 1 -a "$(MDNS)" = 1 || { echo "lwip-bench needs LWIP=1 MDNS=1"; exit 1; }
	@mkdir -p $(OUT)/lwip-bench
	$(RV)gcc $(subst $(RVARCH),rv32im_zicsr,$(RVFLAGS)) -I$(EX)/include $(LWIP_INC) $(LWIP_DEFS) -nostartfiles \
	  -Wl,--gc-sections -T $(EX)/arch/rv32/soc.ld -Wl,--defsym=vfprintf=__i_vfprintf $(LDWRAP) -o $(OUT)/lwip-bench/lwip_bench.elf \
	  $(EX)/arch/rv32/start.S $(EX)/test/lwip_bench.c $(NET)/net_lwip.c $(NET)/ra_sched.c $(NET)/soc_string.c $(addprefix $(LWIP_SRC)/src/,$(LWIP_CSRC)) -lc -lgcc
	$(PYTHON) -I $(EX)/test/lwip_bench.py $(OUT)/lwip-bench/lwip_bench.elf

lwip-test: lwip-host
	$(PYTHON) -I $(EX)/test/lwip_test.py $(OUT)/lwip-host/lwip_host $(if $(filter 1,$(MDNS)),--mdns)

test: $(GEN_H)
	$(PYTHON) -I $(EX)/test/test_ccm.py sw
	GEN=$(GEN) $(PYTHON) -I $(EX)/test/test_ccm.py hw

txpwr-test: check-nimble $(OUT)/native/include/syscfg/syscfg.h $(GEN_H)
	gcc -O1 -g -DSOC_NATIVE $(CFLAGS_COMMON) $(subst $(OUT)/$(T)/include,$(OUT)/native/include,$(INC)) \
	  -o $(OUT)/txpwr_test $(EX)/test/txpwr_test.c $(DRV)/src/ble_hw.c $(DRV)/src/aes128.c $(DRV)/src/ble_ccm.c $(DRV)/src/ccm_hw.c \
	  $(EX)/src/rxcal.c
	$(OUT)/txpwr_test

enc-test: check-nimble $(OUT)/native/include/syscfg/syscfg.h $(GEN_H)
	gcc -O1 -g -DSOC_NATIVE $(CFLAGS_COMMON) $(subst $(OUT)/$(T)/include,$(OUT)/native/include,$(INC)) -I$(EX)/arch/native \
	  -o $(OUT)/enc_test $(EX)/test/enc_test.c $(DRV)/src/ble_hw.c $(DRV)/src/aes128.c $(DRV)/src/ble_ccm.c $(DRV)/src/ccm_hw.c \
	  $(EX)/arch/native/aes_model.c $(EX)/src/rxcal.c
	$(OUT)/enc_test

# the Router Advertisement timing (net/ra_sched.c, RFC 4861 6.2.4 / 6.2.6) on the host
ra-test:
	@mkdir -p $(OUT)
	gcc -O1 -g -Wall -Wextra -I$(EX)/include -o $(OUT)/ra_sched_test $(EX)/test/ra_sched_test.c $(NET)/ra_sched.c
	$(OUT)/ra_sched_test

rfcat-test: $(GEN)/sdrsoc/rfcat_limits.h
	@mkdir -p $(OUT)
	gcc -O1 -g -Wall -Wextra -I$(GEN) -I$(EX)/include -o $(OUT)/rfcat_test $(EX)/test/rfcat_test.c $(EX)/src/rfcat_bits.c
	$(OUT)/rfcat_test

# the acknowledgement builder for the core (otrcp/src/swack.c) against a reference from the standard
swack-test:
	@mkdir -p $(OUT)
	gcc -O1 -g -Wall -Wextra -I$(OTRCP)/include -I$(DRV)/src -o $(OUT)/swack_test $(EX)/test/swack_test.c $(OTRCP)/src/swack.c \
	  $(DRV)/src/aes128.c
	$(PYTHON) -I $(EX)/test/swack_test.py $(OUT)/swack_test

lonotice-test:
	@mkdir -p $(OUT)
	gcc -O1 -g -Wall -I$(EX)/include -o $(OUT)/lonotice_test $(EX)/test/lonotice_test.c $(EX)/src/lonotice_rules.c
	$(OUT)/lonotice_test

smoke:
	$(PYTHON) -I $(EX)/test/hci_smoke.py $(OUT)/native/sdrsoc-ll
	$(PYTHON) -I $(EX)/test/hci_smoke.py $(OUT)/native/sdrsoc-ll --no-txscale
	$(PYTHON) -I $(EX)/test/privacy_smoke.py $(OUT)/native/sdrsoc-ll

corestat-smoke:
	$(PYTHON) -I $(EX)/test/corestat_smoke.py $(OUT)/native/sdrsoc-ll

# the host-silence timer (hci_mbox.c) on a native build with a 2 s period, in its own OUT subdirectory
silence-smoke: check-nimble
	$(MAKE) --no-print-directory -f $(EX)/Makefile native OUT=$(OUT)/silence2s HCI_DEFS=-DSOC_HCI_HOST_SILENCE_US=2000000
	$(PYTHON) -I $(EX)/test/hci_silence_smoke.py $(OUT)/silence2s/native/sdrsoc-ll 2.0

rpa-bench: $(GEN_H)
	NIMBLE=$(NIMBLE) $(PYTHON) -I $(EX)/test/rpa_bench.py $(OUT)

air-test:
	$(PYTHON) -I $(EX)/test/conn_air.py $(OUT)/native/sdrsoc-ll
	$(PYTHON) -I $(EX)/test/enc_air.py $(OUT)/native/sdrsoc-ll --ccm engine $(STAGE_ARG)
	$(PYTHON) -I $(EX)/test/enc_air.py $(OUT)/native/sdrsoc-ll --ccm engine --bank257 $(STAGE_ARG)
	$(PYTHON) -I $(EX)/test/enc_air.py $(OUT)/native/sdrsoc-ll --ccm c $(STAGE_ARG)
	$(PYTHON) -I $(EX)/test/enc_air.py $(OUT)/native/sdrsoc-ll --ccm c --aes-ns 4000 $(STAGE_ARG)
	$(PYTHON) -I $(EX)/test/lonotice_air.py $(OUT)/native/sdrsoc-ll

enc-air:
	$(PYTHON) -I $(EX)/test/enc_air.py $(OUT)/native/sdrsoc-ll --ccm engine $(STAGE_ARG)
	$(PYTHON) -I $(EX)/test/enc_air.py $(OUT)/native/sdrsoc-ll --ccm engine --bank257 $(STAGE_ARG)
	$(PYTHON) -I $(EX)/test/enc_air.py $(OUT)/native/sdrsoc-ll --ccm c $(STAGE_ARG)
	$(PYTHON) -I $(EX)/test/enc_air.py $(OUT)/native/sdrsoc-ll --ccm c --aes-ns 4000 $(STAGE_ARG)

lonotice-air:
	$(PYTHON) -I $(EX)/test/lonotice_air.py $(OUT)/native/sdrsoc-ll

# ---- OpenThread's radio co-processor beside NimBLE (otrcp/) ----------------------------------------------------
# OT_SRC: the OpenThread tree (default ext/openthread, e40106e). OT_VERSION: the version string the RCP reports
# (default: the tree's short commit, -dirty with local changes; not `git describe`, whose answer depends on how deep
# the clone is). The libraries are built by CMake (otrcp/CMakeLists.txt) into
# $(OUT)/otrcp-libs-rv32 and -native; the firmware links them with NimBLE, the platform layer and main.c's joint loop.
OT_SRC        ?= $(EX)/ext/openthread
OT_VERSION    ?= $(shell git -C $(OT_SRC) describe --always --dirty --abbrev=7 --exclude='*' 2>/dev/null || echo nogit)
OTRCP         := $(EX)/otrcp
# SWACK=1: 802.15.4 acknowledgements are made by this firmware (otrcp/src/swack.c, radio.c "acknowledgements from this
# firmware") and sent by the radio's timed transmitter; the radio's own automatic acknowledgement stays off. Needs a
# radio with the Thread block (CAPS ZTHREAD); on one without, the build behaves as without SWACK.
OTRCP_SRC     := $(OTRCP)/src/system.c $(OTRCP)/src/radio.c $(OTRCP)/src/diag.c $(if $(filter 1,$(SWACK)),$(OTRCP)/src/swack.c)
SWACK_DEFS    := $(if $(filter 1,$(SWACK)),-DSOC_OTR_SWACK)
OT_LIBS        = $(addprefix $(OUT)/otrcp-libs-$(1)/ot/,src/ncp/libopenthread-rcp.a src/core/libopenthread-radio.a \
	src/lib/spinel/libopenthread-spinel-rcp.a src/lib/hdlc/libopenthread-hdlc.a third_party/mbedtls/repo/library/libmbedcrypto.a)
OT_INC         = -I$(OTRCP)/include -I$(OT_SRC)/include -I$(OT_SRC)/examples/platforms $(if $(OTRCP_EUI64),-DOTRCP_EUI64=$(OTRCP_EUI64))
# OTRCP_EUI64: the RCP's EUI-64 as eight comma-separated bytes (otrcp/src/radio.c; default a placeholder)
OTRCP_EUI64   ?=
check-ot:
	@test -f $(OT_SRC)/include/openthread/platform/radio.h || { echo "OT_SRC=$(OT_SRC) is not an OpenThread tree: $(GET_EXT)"; exit 1; }

otrcp-libs: check-ot
	@mkdir -p $(OUT)
	cmake -GNinja -S $(OTRCP) -B $(OUT)/otrcp-libs-rv32 -DOT_SRC=$(OT_SRC) -DOT_PACKAGE_VERSION=$(OT_VERSION) -DCMAKE_BUILD_TYPE=MinSizeRel \
	  -DCMAKE_TOOLCHAIN_FILE=$(OTRCP)/toolchain-rv32.cmake -DRVARCH=$(RVARCH) > $(OUT)/otrcp-libs-rv32.cfg.log
	ninja -C $(OUT)/otrcp-libs-rv32 otrcp-libs > $(OUT)/otrcp-libs-rv32.log
	cmake -GNinja -S $(OTRCP) -B $(OUT)/otrcp-libs-native -DOT_SRC=$(OT_SRC) -DOT_PACKAGE_VERSION=$(OT_VERSION) -DCMAKE_BUILD_TYPE=Debug \
	  > $(OUT)/otrcp-libs-native.cfg.log
	ninja -C $(OUT)/otrcp-libs-native otrcp-libs > $(OUT)/otrcp-libs-native.log

vpath %.c $(OTRCP)/src

native-otrcp: check-nimble check-ot $(OUT)/native-ot/include/syscfg/syscfg.h
	@mkdir -p $(OUT)/native-ot/obj
	$(MAKE) --no-print-directory -f $(EX)/Makefile T=native-ot $(OUT)/native-ot/nimble-otrcp
NATIVE_OT_OBJ = $(patsubst %.c,$(OUT)/native-ot/obj/%.o,$(notdir $(NIMBLE_SRC) $(OUR_SRC) $(OTRCP_SRC) \
	arch/native/sim.c arch/native/aes_model.c arch/native/ieee802154_model.c $(if $(filter 1,$(RFCAT)),arch/native/net_model.c)))
$(OUT)/native-ot/obj/%.o: %.c $(OUT)/native-ot/include/syscfg/syscfg.h $(GEN_H)
	gcc -O2 -g -DSOC_NATIVE -DSOC_OTRCP $(CFLAGS_COMMON) $(INC) $(OT_INC) -c $< -o $@
$(OUT)/native-ot/nimble-otrcp: $(NATIVE_OT_OBJ) $(call OT_LIBS,native)
	g++ -o $@ $(NATIVE_OT_OBJ) -Wl,--start-group $(call OT_LIBS,native) -Wl,--end-group -lutil

rv32-otrcp: check-nimble check-ot $(OUT)/rv32-ot/include/syscfg/syscfg.h
	@mkdir -p $(OUT)/rv32-ot/obj
	$(MAKE) --no-print-directory -f $(EX)/Makefile T=rv32-ot $(OUT)/rv32-ot/nimble-otrcp.elf
RV_OT_OBJ = $(patsubst %.c,$(OUT)/rv32-ot/obj/%.o,$(notdir $(NIMBLE_SRC) $(OUR_SRC) $(OTRCP_SRC) $(RV_STR_SRC) arch/rv32/arch.c)) \
	$(OUT)/rv32-ot/obj/start.o $(call LWIP_OBJ,rv32-ot)
$(OUT)/rv32-ot/obj/lwip/%.o: $(LWIP_SRC)/src/%.c $(NET)/lwip/lwipopts.h
	@mkdir -p $(dir $@)
	$(RV)gcc $(RVFLAGS) -DSOC_OTRCP $(CFLAGS_COMMON) -c $< -o $@
$(OUT)/rv32-ot/obj/%.o: %.c $(OUT)/rv32-ot/include/syscfg/syscfg.h $(GEN_H)
	$(RV)gcc $(RVFLAGS) -DSOC_OTRCP $(CFLAGS_COMMON) $(INC) $(OT_INC) -c $< -o $@
$(OUT)/rv32-ot/obj/start.o: $(EX)/arch/rv32/start.S
	$(RV)gcc $(RVFLAGS) -c $< -o $@
$(OUT)/rv32-ot/nimble-otrcp.elf: $(RV_OT_OBJ) $(call OT_LIBS,rv32) $(EX)/arch/rv32/soc.ld
	$(RV)gcc -march=rv32im -mabi=ilp32 -specs=picolibc.specs -nostartfiles -Wl,--gc-sections -T $(EX)/arch/rv32/soc.ld \
	  -Wl,--defsym=vfprintf=__i_vfprintf $(LDSTACK) $(LDWRAP) -Wl,-Map,$(OUT)/rv32-ot/nimble-otrcp.map -o $@ $(RV_OT_OBJ) \
	  -Wl,--start-group $(call OT_LIBS,rv32) -Wl,--end-group -lc -lgcc
	$(RV)size $@
	$(RV)objcopy -O binary $@ $(OUT)/rv32-ot/nimble-otrcp.bin

# the ISS has no C extension: OpenThread and the bench are built for rv32im_zicsr (libraries in otrcp-libs-rv32im)
otrcp-bench: check-nimble check-ot $(OUT)/rv32-ot/include/syscfg/syscfg.h $(GEN_H)
	@test -f $(OUT)/otrcp-libs-rv32im/build.ninja || cmake -GNinja -S $(OTRCP) -B $(OUT)/otrcp-libs-rv32im -DOT_SRC=$(OT_SRC) -DOT_PACKAGE_VERSION=$(OT_VERSION) \
	  -DCMAKE_BUILD_TYPE=MinSizeRel -DCMAKE_TOOLCHAIN_FILE=$(OTRCP)/toolchain-rv32.cmake -DRVARCH=rv32im_zicsr \
	  > $(OUT)/otrcp-libs-rv32im.cfg.log
	ninja -C $(OUT)/otrcp-libs-rv32im otrcp-libs > $(OUT)/otrcp-libs-rv32im.log
	@mkdir -p $(OUT)/otrcp-bench
	$(RV)gcc $(subst $(RVARCH),rv32im_zicsr,$(RVFLAGS)) -DSOC_OTRCP $(CFLAGS_COMMON) \
	  $(subst $(OUT)/$(T)/include,$(OUT)/rv32-ot/include,$(INC)) $(OT_INC) -nostartfiles -Wl,--gc-sections \
	  -T $(EX)/arch/rv32/soc.ld -Wl,--defsym=vfprintf=__i_vfprintf -o $(OUT)/otrcp-bench/otrcp_bench.elf \
	  $(EX)/arch/rv32/start.S $(EX)/test/otrcp_bench.c $(OTRCP_SRC) $(if $(filter 1,$(SWACK)),$(DRV)/src/aes128.c $(DRV)/src/ccm_hw.c) $(EX)/src/rxcal.c $(NPL)/src/npl_bare.c $(EX)/src/soc_hal_timer.c \
	  $(NIMBLE)/porting/nimble/src/os_cputime.c $(EX)/arch/rv32/arch.c \
	  -Wl,--start-group $(addprefix $(OUT)/otrcp-libs-rv32im/ot/,src/ncp/libopenthread-rcp.a src/core/libopenthread-radio.a \
	  src/lib/spinel/libopenthread-spinel-rcp.a src/lib/hdlc/libopenthread-hdlc.a \
	  third_party/mbedtls/repo/library/libmbedcrypto.a) -Wl,--end-group -lc -lgcc
	$(PYTHON) -I $(EX)/test/otrcp_bench.py $(OUT)/otrcp-bench/otrcp_bench.elf $(if $(filter 1,$(SWACK)),--swack)
