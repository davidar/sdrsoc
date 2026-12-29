# SPDX-License-Identifier: MIT
"""Simulations of the SoC, and what they share. ../../tests runs most of them; `python -m sdrsoc.sim.NAME` runs the scripts.

    fwradio      the RadioPort of the radio that ../../../firmware is written for
    tools        the HDL tools, the firmware images, and the Verilator builds
    programs     small C programs for the core, compiled when they are needed
    merge        CmdMerge alone, in Amaranth's simulator: also for a design that wants to test its own RadioPort
    soc_vsim     the Soc on Verilator, with tb_soc.v around it
    nimble_ifs   ... with NimBLE's controller on it: how long after a scan request the reply is ready
    otrcp_bench  the Soc with IO page 9 on Verilator, driven by a list of events
    joint        the Soc with everything on it, between a BLE peer, an 802.15.4 neighbour and both hosts that react to it
"""
