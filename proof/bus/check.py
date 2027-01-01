# SPDX-License-Identifier: MIT
"""Prove local Wishbone/FIFO interface rules on the generated joint SoC."""
import os
from pathlib import Path
import re
import subprocess
import tempfile

from amaranth.back import rtlil
from sdrsoc.sim.fwradio import FIRMWARE_RADIO
from sdrsoc.soc import Soc

HERE = Path(__file__).resolve().parent


def port(il, instance, name):
    """Follow the actual instance connection. Amaranth numbers duplicate names."""
    cell, = re.findall(rf"^  cell \\[^ ]+ \\{instance}\n(.*?)^  end$", il, re.M | re.S)
    wire, = re.findall(rf"^    connect \\{name} \\([\w$]+)(?: \[[0-9:]+\])?$", cell, re.M)
    return wire


def extract(il):
    for pin, signal in (("CYC", "cyc"), ("STB", "stb"), ("ACK", "ack"), ("WE", "we"),
                        ("ADR", "adr"), ("DAT_MOSI", "dat_w")):
        if port(il, "cpu", "dBusWishbone_" + pin) != "dbus_" + signal:
            raise ValueError(f"unexpected CPU connection for {pin}")
    if port(il, "cmdf", "r_data") != port(il, "merge", "cpu_cmd"):
        raise ValueError("unexpected merge data wiring")
    aliases = {}
    for fifo in ("cmdf", "txf", "stxf"):
        for pin in ("w_en", "w_port__data", "w_rdy", "r_en"):
            aliases[fifo + "_" + pin] = port(il, fifo, pin)
    aliases["cmdf_level"] = port(il, "cmdf", "level")
    if aliases["cmdf_r_en"] != port(il, "merge", "cpu_take"):
        raise ValueError("unexpected dequeue wiring")
    if not port(il, "cmdf", "r_rdy") == port(il, "merge", "cpu_rdy") == "cpu_rdy":
        raise ValueError("unexpected ready wiring")
    if aliases.pop("cmdf_w_port__data") != "dbus_dat_w":
        raise ValueError("unexpected command data wiring")
    commands = ["read_rtlil soc.il", "hierarchy -top soc", "proc", "cd soc",
                "delete c:cpu c:merge c:aes", "delete -output o:*"]
    commands += [f"rename {wire} {key}" for key, wire in aliases.items()]
    inputs = "dbus_cyc dbus_stb dbus_we dbus_adr dbus_dat_w core_rst soc_rst cmdf_r_en txf_r_en stxf_r_en".split()
    outputs = ["dbus_ack", "cpu_rdy"] + [x for x in aliases if x not in inputs]
    commands += ["expose -input " + " ".join("w:" + k for k in inputs),
                 "expose " + " ".join("w:" + k for k in outputs),
                 "cd ..", "flatten", "opt_clean -purge", "memory_map", "opt -full",
                 "setattr -unset init w:*", "check -assert", "write_verilog -noattr cut.v"]
    return "\n".join(commands)


def yosys(path, script):
    (path / "run.ys").write_text(script + "\n")
    with (path / "log").open("w") as log:
        result = subprocess.run([os.getenv("YOSYS", "yosys"), "-s", "run.ys"],
                                cwd=path, stdout=log, stderr=subprocess.STDOUT)
    if result.returncode:
        raise RuntimeError("\n".join((path / "log").read_text().splitlines()[-24:]))


def position(path):
    yosys(path, """read_rtlil soc.il
hierarchy -top soc.cmdf
rename soc.cmdf queue
proc
expose w:produce w:consume
memory_collect
write_verilog -noattr queue.v""")
    # Add a passive read of one arbitrary slot. Keep the actual storage,
    # the functional read port and the write port intact.
    queue = (path / "queue.v").read_text()
    if queue.count("module queue(") != 1 or "reg [31:0] storage [63:0];" not in queue:
        raise ValueError("unexpected command FIFO layout")
    queue = queue.replace("module queue(", "module queue(watch, watched, ")
    queue = queue.replace("endmodule", """
  input [5:0] watch;
  output [31:0] watched;
  assign watched = storage[watch];
endmodule""")
    (path / "tapped.v").write_text(queue)
    (path / "position.v").write_text((HERE / "position.v").read_text())
    yosys(path, """read_verilog -sv tapped.v position.v
hierarchy -top position
proc
flatten
memory_map
setattr -unset init w:*
opt
check -assert
sat -seq 2 -set reset 1 -prove-skip 1 -prove base_ok 1 -verify
sat -seq 2 -set reset 0 -prove-skip 1 -prove step_ok 1 -verify -show-ports""")


def main():
    soc = Soc([], radio=FIRMWARE_RADIO, core="min_strict", otrcp=True, trng="model", eb=True, aes="aesccm")
    il = rtlil.convert(soc, name="soc", ports=soc.ports())
    build = HERE.parent / "build"
    build.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=build) as tmp:
        path = Path(tmp)
        (path / "soc.il").write_text(il)
        yosys(path, extract(il))
        (path / "rules.v").write_text((HERE / "rules.v").read_text())
        yosys(path, "read_verilog -sv cut.v rules.v\nprep -flatten -top rules\ncheck -assert\n" +
              "sat -seq 2 -set reset 1 -prove-skip 1 -prove base_ok 1 -verify\n"
              "sat -seq 2 -set reset 0 -prove-skip 1 -prove ok 1 -verify -show-ports -show-regs\n" +
              # Controls: a continuously offered word can remain blocked without service.
              "\n".join("sat -seq 4 -set reset 0 -set cyc 1 -set stb 1 -set we 1 -set valid_count 1 "
                        "-set-at 1 ack 0 -set-at 2 ack 0 -set-at 3 ack 0 "
                        f"-set take 0 -set adr {addr >> 2} -prove-skip 3 -prove ack 1 -falsify"
                        for addr in (0x80003000, 0x80002008, 0x80009208)))
        position(path)
    print("Passed bus, queue and selected-word step rules")


if __name__ == "__main__":
    main()
