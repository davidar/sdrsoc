# SPDX-License-Identifier: MIT
"""Check the default MacTx CSMA timing bound with Yosys SAT."""
import os
from pathlib import Path
import subprocess
import re

from amaranth.back import rtlil
from amaranth_zigbee import mac


def main():
    here = Path(__file__).resolve().parent
    out = here.parent / "build" / "mac"
    out.mkdir(parents=True, exist_ok=True)
    dut = mac.MacTx()
    (out / "mac.il").write_text(rtlil.convert(dut, name="mac"))
    if (dut.hs, mac.CCA_SYMS, mac.ST_CAF, mac.MAC_CFG_DEFAULTS[mac.CFG_MAX_BACKOFFS],
            mac.MAC_CFG_DEFAULTS[mac.CFG_BE]) != (960, 8, 2, 4, 0x53):
        raise ValueError("MacTx configuration changed. Revisit the timing contract.")
    # Each attempt has LOAD, LOAD2, BACKOFF exit, CCA exit and DECIDE,
    # plus 40 half-symbols per random slot and 16 for carrier assessment.
    exponents = [3, 4, 5, 5, 5]
    slots = [(1 << be) - 1 for be in exponents]
    attempts = [5 + (40 * r + 16) * dut.hs for r in slots]
    bound = sum(attempts)
    states = [f"localparam {k} = {v};" for k, v in dut.fsm_encoding.items()]
    (out / "states.vh").write_text("\n".join(states + [f"localparam LIMIT = {bound};\n"]))
    (out / "bound.vh").write_text("".join(
        f"{i}: begin later={sum(attempts[i+1:])}; max_r={slots[i]}; expected_be={be}; end\n"
        for i, be in enumerate(exponents)))
    (out / "check.sv").write_text((here / "check.sv").read_text())
    # Hold the half-symbol timer register, leaving the rest of the netlist intact.
    stalled, count = re.subn(
        r"(?m)^    connect \\D [^\n]+(?=\n    connect \\CLK [^\n]+\n    connect \\Q \\t\n)",
        lambda _: r"    connect \D \t", (out / "mac.il").read_text())
    if count != 1:
        raise ValueError("Expected a single timer register")
    (out / "stalled.il").write_text(stalled)
    for mode in ["normal", "busy", "stalled"]:
        flags = "-DBUSY" if mode == "busy" else ""
        control = mode == "stalled"
        script = f"""read_rtlil {'stalled' if control else 'mac'}.il
proc
expose mac/w:t mac/w:pre mac/w:r mac/w:be mac/w:nb mac/w:seen
read_verilog -formal -sv {flags} check.sv
prep -top top -flatten
memory_map
opt_clean
check -assert
setattr -unset init w:*
sat -seq 2 -prove ok 1 -prove-skip 1 {'-falsify' if control else '-verify'} -show state -show rank -show valid -show nb
"""
        log = out / (mode + ".log")
        with log.open("w") as f:
            subprocess.run([os.getenv("YOSYS", "yosys"), "-p", script], cwd=out,
                           stdout=f, stderr=subprocess.STDOUT, check=True)
        print(mode, "counterexample as expected" if control else "proved")
    print(f"CSMA decision within {bound} clocks ({bound / 120000:.6f} ms at 120 MHz)")


if __name__ == "__main__":
    main()
