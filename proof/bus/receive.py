# SPDX-License-Identifier: MIT
"""Read response and interrupt rule at the actual Spinel FIFO pins."""
from check import HERE, Soc, FIRMWARE_RADIO, rtlil, port, yosys
from pathlib import Path
import argparse
import hashlib
import json
import tempfile


def prove(path, il, top="soc"):
    if top == "phy.soc":
        # Check port names only in the chosen child. Feed Yosys the full file.
        child = il.split("module \\phy.soc\n")[1].split("\nend\n")[0]
        rename = "rename phy.soc soc\ncd soc\nrename clk local_clk\nrename soc_clk clk\ncd .."
    else:
        child = il
        rename = ""
    for pin, signal in (("CYC", "cyc"), ("STB", "stb"), ("ACK", "ack"), ("WE", "we"),
                        ("ADR", "adr"), ("DAT_MISO", "dat_r")):
        if port(child, "cpu", "dBusWishbone_" + pin) != "dbus_" + signal:
            raise ValueError(f"unexpected CPU connection for {pin}")
    if "connect \\externalInterruptArray { 31'" + "0"*31 + " \\meip [0] }" not in child:
        raise ValueError("unexpected external interrupt connection")
    (path / "soc.il").write_text(il)
    (path / "receive.v").write_text((HERE / "receive.v").read_text())
    yosys(path, f"""read_rtlil soc.il
hierarchy -top {top}
{rename}
proc
cd soc
delete c:cpu c:merge c:aes c:srxf c:trng
delete -output o:*
delete -input i:* i:clk i:rst %u %d
rename {port(child, 'srxf', 'r_rdy')} ready_rx
rename {port(child, 'srxf', 'r_data')} head_rx
rename {port(child, 'srxf', 'r_en')} pop_rx
expose -input w:dbus_cyc w:dbus_stb w:dbus_we w:dbus_adr w:dbus_dat_w w:core_rst w:soc_rst w:head_rx w:ready_rx
expose w:dbus_ack w:dbus_dat_r w:pop_rx w:meip w:irq_en
cd ..
flatten
opt_clean -purge
memory_collect
delete t:$mem_v2
setundef -undriven -anyseq
setattr -unset init w:*
opt -full
setundef -undriven -anyseq
check -assert
read_verilog -sv receive.v
prep -flatten -top receive
check -assert
sat -seq 2 -prove-skip 1 -prove ok 1 -verify -show-ports
sat -seq 2 -prove pop 0 -falsify
sat -seq 2 -prove-skip 1 -prove wake 0 -falsify
sat -seq 2 -prove-skip 1 -prove returned 0 -falsify""")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--recording", type=Path)
    parser.add_argument("--batch", type=Path, help="match the linked dispatch proof directory")
    args = parser.parse_args()
    if args.batch and not args.recording:
        parser.error("--batch requires --recording")
    build = HERE.parent / "build"
    build.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=build) as tmp:
        if args.recording:
            from sdrsoc.sim.tools import BUILD
            meta = json.loads((args.recording / "run.trace.json").read_text())
            if args.batch:
                batch = json.loads((args.batch / "proj/batch.json").read_text())
                if batch["sha256"] != meta["firmware"]:
                    raise ValueError("recording and dispatch firmware disagree")
                print(f"Matched firmware SHA256 {batch['sha256']}")
            exe, = [p for p in (BUILD / "progress-phy").glob("*/obj/Vphy")
                    if hashlib.sha256(p.read_bytes()).hexdigest() == meta["simulator"]]
            il = (exe.parent.parent / "dut.il").read_bytes()
            if hashlib.sha256(il).hexdigest() != meta["rtlil"]:
                raise ValueError("recording and hardware disagree")
            prove(Path(tmp), il.decode(), "phy.soc")
        else:
            soc = Soc([], radio=FIRMWARE_RADIO, core="min_strict", otrcp=True, trng="model", eb=True, aes="aesccm")
            prove(Path(tmp), rtlil.convert(soc, name="soc", ports=soc.ports()))
    print("Passed Spinel FIFO read, acknowledgement, payload and IRQ rules")
