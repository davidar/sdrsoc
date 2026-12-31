# SPDX-License-Identifier: MIT
"""What the simulations need from the machine, all of it named by the environment:

    SDRSOC_HDL_BIN    a directory with yosys, verilator, iverilog and vvp, searched before PATH (optional)
    SDRSOC_OTRCP_FW   the firmware image with NimBLE and OpenThread's RCP. Default: where the command in FIRMWARE leaves it
    SDRSOC_JOINT_FW   the same firmware with its health counters and with packets prepared ahead. Default: likewise

The .elf must lie beside each image. firmware() raises when an image is missing: a run that left those tests out would look like one
that passed them. Simulators are built under gateware/build, by the hash of all that goes in."""
import contextlib, fcntl, hashlib, os, re, shlex, shutil, subprocess
from pathlib import Path

from amaranth.back import rtlil

REPO = Path(__file__).resolve().parents[3]
BUILD = REPO / "gateware" / "build"

# variable -> (default place under firmware/, how to build it there)
FIRMWARE = {
    "SDRSOC_OTRCP_FW": ("build/rv32-ot/nimble-otrcp.bin", "make -C firmware otrcp-libs rv32-otrcp"),
    "SDRSOC_OTRCP_SWACK_FW": ("build/swack/rv32-ot/nimble-otrcp.bin", "make -C firmware otrcp-libs rv32-otrcp "
                              "OUT=$PWD/firmware/build/swack SWACK=1"),
    "SDRSOC_JOINT_FW": ("build/full/rv32-ot/nimble-otrcp.bin", "make -C firmware otrcp-libs rv32-otrcp OUT=$PWD/firmware/build/full "
                        "CORESTAT=1 MBOX_CHUNK=16 STAGE=2 PLAIN_FIT=1 TX_FIT=\"25 450\""),
}


def firmware(var):
    """The image that $var names, or the default one."""
    place, make = FIRMWARE[var]
    p = Path(os.environ.get(var) or REPO / "firmware" / place)
    if not p.is_file(): raise FileNotFoundError(f"{p} does not exist. Build it ({make}), or give ${var} the path of such an image")
    if not p.with_suffix(".elf").is_file(): raise FileNotFoundError(f"{p}: its .elf has to lie beside it")
    return p


def tool_env():
    """The environment with $SDRSOC_HDL_BIN in front of PATH."""
    e = dict(os.environ); d = e.get("SDRSOC_HDL_BIN")
    if d: e["PATH"] = d + os.pathsep + e.get("PATH", "")
    return e


def find_tool(name): return shutil.which(name, path=tool_env().get("PATH"))


def missing_tools(*names):
    """None, or what a test gives as its reason to skip."""
    gone = [n for n in names if not find_tool(n)]
    return f"{', '.join(gone)} not found ($SDRSOC_HDL_BIN or PATH)" if gone else None


def symbol(image, name):
    """The address of a symbol in the .elf beside an image, or None."""
    out = subprocess.run(["riscv64-unknown-elf-nm", str(Path(image).with_suffix(".elf"))], capture_output=True, text=True, check=True).stdout
    m = re.search(rf"^([0-9a-f]+) \w {re.escape(name)}$", out, re.M)
    return int(m.group(1), 16) if m else None


def verilate(kind, top, name, ports, files, args):
    """Amaranth -> Yosys -> Verilog -> Verilator. files: the Verilog and C++ beside the netlist; args: for Verilator. Returns the
    simulator, V<top module>, in a directory of its own, which is there already if nothing has changed."""
    text = rtlil.convert(top, name=name, ports=ports, emit_src=False)
    h = hashlib.sha256(text.encode() + repr(args).encode())
    for f in files: h.update(Path(f).read_bytes())
    d = BUILD / kind / h.hexdigest()[:16]; exe = d / "obj" / ("V" + args[args.index("--top-module") + 1])
    with lock(d):
        if exe.exists(): return exe
        (d / "dut.il").write_text(text)
        _run(["yosys", "-q", "-p", f"read_rtlil {d / 'dut.il'}; proc -nomux -norom; memory_collect; write_verilog -norename {d / 'dut.v'}"])
        _run(["verilator", "-O3", "-Wno-fatal", "-Wno-lint", "-Wno-style", "-Wno-MULTIDRIVEN", *args, "-Mdir", str(d / "obj"),
              str(d / "dut.v"), *map(str, files)])
    return exe


@contextlib.contextmanager
def lock(d):
    """d, made if need be, for this process alone: tests may run in parallel (pytest -n)"""
    d.mkdir(parents=True, exist_ok=True)
    with open(d / "lock", "w") as f: fcntl.flock(f, fcntl.LOCK_EX); yield


def _run(cmd):
    r = subprocess.run(cmd, capture_output=True, text=True, env=tool_env())
    if r.returncode: raise RuntimeError(f"{shlex.join(cmd)}\n{r.stdout[-3000:]}{r.stderr[-3000:]}")
