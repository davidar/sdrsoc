# SPDX-License-Identifier: MIT
"""Small C programs that run on the core in the simulations. build(name) compiles one with riscv64-unknown-elf-gcc, against the firmware's own
register headers, the generated ones among them, and returns the .bin. The radio's opcodes that those headers lack come from fwradio.py. ccmtime and ccmport link the firmware's CCM code unchanged."""
import hashlib, subprocess
from pathlib import Path

from ... import fwheaders
from .. import fwradio as F
from ..tools import BUILD, REPO, lock

HERE = Path(__file__).resolve().parent
FW = REPO / "firmware"; DRV = FW / "ble/driver/src"
GEN = BUILD / "programs/gen"
INC = [HERE, GEN, FW / "include", FW / "otrcp/include", DRV]
CCM = [DRV / "ccm_hw.c", DRV / "ble_ccm.c"]
PROGRAMS = {"hello": [], "irqlat": [], "selftest": [], "captures": [], "trngdump": [], "otrcp_stub": [], "ccmtime": CCM, "ccmport": CCM}
FLAGS = ["-march=rv32imac_zicsr", "-mabi=ilp32", "-Os", "-ffreestanding", "-nostdlib", "-Wall", "-Wextra", "-specs=picolibc.specs",
         "-nostartfiles", "-DSOC_AES_HW", *(f"-D{n}={getattr(F, n)}u" for n in ("OP_PUSH", "OP_PUSH3", "OP_GO", "SRC_MAC"))]


def headers():
    """the firmware's generated headers, in GEN"""
    with lock(GEN):
        for name, text in fwheaders.HEADERS.items():
            p = GEN / name
            if not p.exists() or p.read_text() != text(): fwheaders.write(p)


def build(name):
    headers()
    src = [HERE / "crt0.S", HERE / f"{name}.c", *PROGRAMS[name]]
    h = hashlib.sha256(repr(FLAGS).encode())
    for f in [*src, HERE / "link.ld", *sorted(p for d in INC for p in d.rglob("*.h"))]: h.update(f.read_bytes())
    d = BUILD / "programs" / f"{name}-{h.hexdigest()[:16]}"; out = d / f"{name}.bin"
    with lock(d):
        if out.exists(): return out
        elf = d / f"{name}.elf"
        subprocess.run(["riscv64-unknown-elf-gcc", *FLAGS, *(f"-I{i}" for i in INC), "-T", HERE / "link.ld", *src, "-lgcc", "-o", elf], check=True)
        subprocess.run(["riscv64-unknown-elf-objcopy", "-O", "binary", elf, out], check=True)
    return out
