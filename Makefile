# SPDX-License-Identifier: MIT
# The firmware has its own Makefile: make -C firmware
#   make cores            the cores of cores/manifest.json, generated into cores/build (git, JDK, sbt; about 2 minutes the first time)
#   make check            what is generated against the manifest, and cores.py itself (Python only)

cores:
	python3 cores/cores.py build
check:
	python3 cores/test_cores.py
	python3 cores/cores.py check
.PHONY: check cores
