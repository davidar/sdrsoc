# SPDX-License-Identifier: MIT
import pytest

from sdrsoc.sim.tools import missing_tools


def pytest_runtest_setup(item):
    if item.get_closest_marker("verilator") and (why := missing_tools("yosys", "verilator", "riscv64-unknown-elf-gcc")): pytest.skip(why)
