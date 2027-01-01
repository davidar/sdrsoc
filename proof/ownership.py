# SPDX-License-Identifier: MIT
"""Run with the gateware venv and Yosys on PATH. No board or firmware build needed.

Check the SoC side of TX ownership starting with arbitrary register values.
The environment supplies accepted bus accesses (d_go), the merged command
stream, and the radio's buf_idle. This does not establish that they arrive.
The address and history length are deliberately fixed contract values.
"""
import os
from pathlib import Path
import subprocess
import tempfile

from amaranth.back import rtlil
from sdrsoc.sim.fwradio import FIRMWARE_RADIO
from sdrsoc.soc import Soc


# Retain the address decoder, command classification and owner state machine.
# cmd_out is the SoC's name for the merged word. Remove unrelated instances
# before pruning unused cones. Strip init so the start can be any clock.
CUT = """
read_rtlil soc.il
hierarchy -top soc
proc
cd soc
delete c:cpu c:merge c:aes
delete -output o:*
expose -input w:dbus_adr w:dbus_dat_w w:dbus_we w:d_go w:cmd_out w:out_cpu w:out_stb w:core_rst w:soc_rst
expose w:owned w:refused w:hist w:idle_t
cd ..
flatten
opt_clean -purge
memory_map
opt_clean -purge
setattr -unset init w:*
check -assert
select -module soc
"""


def access(t, claim):
    return (f"-set-at {t} d_go 1 -set-at {t} dbus_we 1 "
            f"-set-at {t} dbus_adr {0x800090C0 >> 2} -set-at {t} dbus_dat_w {claim}")


def check(t, inputs, goal, *, counterexample=False):
    # Yosys numbers states from 1. Inspect the state after the access at t.
    mode = "-falsify" if counterexample else "-verify"
    return (f"sat -seq {t + 1} -set rst 0 -set soc_rst 0 -set core_rst 0 "
            f"{inputs} -prove-skip {t} {goal} {mode} -show owned -show refused -show hist\n")


def main():
    soc = Soc([], radio=FIRMWARE_RADIO, core="min_strict", otrcp=True, trng="model")
    script = CUT
    # No restrictions on concurrent commands, prior ownership or radio status.
    script += check(1, access(1, 0), "-prove owned 0")
    # Eight prior quiet clocks plus the claim clock. Other bus traffic is free.
    for t in (9, 8):
        inputs = f"-set out_stb 0 -set-at {t} buf_idle 1 " + access(t, 1)
        script += check(t, inputs, "-prove owned 1 -prove refused 0", counterexample=t == 8)
    # A fresh claim cannot succeed when MegaPhy still holds buf_idle low.
    script += check(1, "-set-at 1 owned 0 -set-at 1 buf_idle 0 " + access(1, 1),
                    "-prove owned 0 -prove refused 1")
    with tempfile.TemporaryDirectory() as tmp:
        Path(tmp, "soc.il").write_text(rtlil.convert(soc, name="soc", ports=soc.ports()))
        Path(tmp, "check.ys").write_text(script)
        subprocess.run([os.getenv("YOSYS", "yosys"), "-s", "check.ys"], cwd=tmp, check=True)
    print("Passed release, quiet grant, seven-clock counterexample and busy refusal")


if __name__ == "__main__":
    main()
