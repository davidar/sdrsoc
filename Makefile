# SPDX-License-Identifier: MIT
# The firmware has its own Makefile: make -C firmware
#   make cores            the cores of cores/manifest.json, generated into cores/build (git, JDK, sbt; about 2 minutes the first time)
#   make check            what is generated against the manifest, and cores.py itself (Python only)
#   make proof            the core min_strict implements the instruction set (proof/README.md: AnTT, CaDiCaL, Yosys; about 6 minutes, 6 GB)
#   make proof-controls   84 things broken on purpose; needs a finished `make proof`; about an hour. SHARD=i/n: every n-th
OUT ?= $(CURDIR)/proof/build
SHARD ?= 0/1

cores:
	python3 cores/cores.py build
check:
	python3 cores/test_cores.py
	python3 cores/cores.py check
proof:
	sh proof/prove.sh $(OUT)/proof
proof-controls:
	SHARD=$(SHARD) sh proof/controls.sh $(OUT)/proof $(OUT)/controls
.PHONY: check cores proof proof-controls
