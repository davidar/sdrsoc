# SPDX-License-Identifier: MIT
"""Check the receiver enable bank of the actual local PHY simulation build."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import tempfile

from joint import digest

CUT = """read_rtlil dut.il
hierarchy -top phy
proc
cd phy
delete -output o:*
delete c:soc
expose -input w:merged w:passed
expose w:en
cd ..
opt_clean -purge
flatten
opt -full
setattr -unset init w:*
check -assert
write_verilog -noattr cut.v
"""

CHECK = """read_verilog -sv cut.v property.v
prep -flatten -top property_check
check -assert
sat -seq 3 -set rst 0 -prove-skip 2 -prove ok 1 -verify -show-ports
sat -seq 2 -set rst 1 -prove-skip 1 -prove reset_ok 1 -verify
sat -seq 2 -set rst 0 -prove-skip 1 -prove early 1 -falsify
"""


def property_source(options):
    if not options["global_slots"]:
        raise ValueError("requires global slot addressing")
    count = len(options["zigbee"]) + len(options["ble"])
    lines = [f"""module property_check(input clk, rst, passed, input [31:0] merged,
    output ok, reset_ok, early);
  wire [{count-1}:0] en;
  phy dut(.clk(clk), .rst(rst), .merged(merged), .passed(passed), .en(en));
  reg [31:0] prev;
  reg valid;
  always @(posedge clk) begin
    prev <= merged;
    valid <= passed;
  end
  assign reset_ok = &en;
"""]
    for i, (ch, _) in enumerate(options["zigbee"]):
        lines.append(f"""
  // At pre-edge clock n+1, prev holds the gate word from n.
  wire hit{i} = valid && prev[31:24] == 8'h11 && prev[5:0] == 6'd{ch-11};
  reg next{i};
  always @(posedge clk) next{i} <= hit{i} ? prev[8] : en[{i}];
""")
    lines.append("  assign ok = " + " && ".join(
        f"(next{i} == en[{i}])" for i in range(len(options["zigbee"]))) + ";")
    lines.append("  assign early = !hit0 || en[0] == prev[8];\nendmodule")
    return "\n".join(lines)


def prove(exe, options):
    il = exe.parent.parent / "dut.il"
    with tempfile.TemporaryDirectory(dir=exe.parent.parent) as folder:
        path = Path(folder)
        (path / "dut.il").symlink_to(il.resolve())
        (path / "property.v").write_text(property_source(options))
        for name, source in [("cut", CUT), ("verify", CHECK)]:
            (path / "run.ys").write_text(source)
            run = subprocess.run([os.getenv("YOSYS", "yosys"), "-s", "run.ys"], cwd=path,
                                 stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
            if run.returncode:
                raise RuntimeError(run.stdout[-1800:])
    print(f"Verified reset and two-clock updates for {len(options['zigbee'])} slots, one clock insufficient")
    print(f"RTLIL SHA256 {digest(il)}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path)
    args = parser.parse_args()
    from sdrsoc.sim.tools import BUILD
    meta = json.loads((args.folder / "run.trace.json").read_text())
    exe, = [e for e in (BUILD / "progress-phy").glob("*/obj/Vphy") if digest(e) == meta["simulator"]]
    if digest(exe.parent.parent / "dut.il") != meta["rtlil"]:
        raise ValueError("RTLIL changed since recording")
    prove(exe, meta["options"])
