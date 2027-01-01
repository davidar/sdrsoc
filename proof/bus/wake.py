# SPDX-License-Identifier: MIT
"""SAT checks on the min_strict core and its registered interrupt wrapper."""
from pathlib import Path
import argparse
import hashlib
import json
import tempfile
from sdrsoc.soc import verilog_files
from check import HERE, yosys

PINS = dict(exception="CsrPlugin_exceptionPortCtrl_exceptionValids_execute", valid="execute_arbitration_isValid", ins="execute_INSTRUCTION",
            sleep="when_CsrPlugin_l1527", retiring="execute_arbitration_isFiring",
            pc="execute_PC", wake="execute_CsrPlugin_wfiWake",
            mem="execute_MEMORY_ENABLE", mul="execute_IS_MUL", divop="execute_IS_DIV",
            csr="execute_IS_CSR", shift="execute_LightShifterPlugin_isShift",
            rs1="execute_RS1_USE", rs2="execute_RS2_USE",
            dec="decode_arbitration_isFiring", instruction="decode_INSTRUCTION",
            dpc="decode_PC", enabled="CsrPlugin_mie_MEIE", global_en="CsrPlugin_mstatus_MIE",
            pending="CsrPlugin_mip_MEIP", jump="CsrPlugin_interruptJump",
            cause="CsrPlugin_interrupt_code", available="decode_arbitration_isValid",
            dropped="decode_arbitration_removeIt", stalled="execute_arbitration_isStuck",
            fault="CsrPlugin_exceptionPortCtrl_exceptionValidsRegs_execute", trap="CsrPlugin_hadException")


def prove(path, source):
    (path / "cpu.v").write_bytes(source)
    (path / "wake.v").write_bytes((HERE / "wake.v").read_bytes())
    rename = "\n".join(f"rename core.{internal} {label}" for label, internal in PINS.items())
    expose = " ".join("w:" + label for label in PINS)
    yosys(path, f"""read_verilog cpu.v
hierarchy -top VexRiscv_min_strict
proc -norom
flatten
cd VexRiscv_min_strict
{rename}
expose {expose}
cd ..
memory_collect
delete t:$mem_v2
setundef -undriven -anyseq
setattr -unset init w:*
opt_clean -purge
read_verilog -sv wake.v
prep -flatten -top wake_check
check -assert
sat -seq 2 -prove-skip 1 -prove step_ok 1 -verify -show enter,holding,entering,parked,pc,held_pc,dpc,wake,retiring
sat -seq 4 -set-at 1 parked 1 -set-at 1 external 1 -set-at 3 enabled 1 -prove-skip 3 -prove awake 1 -verify -show enter,holding,entering,parked,pc,held_pc,dpc,wake,retiring
sat -seq 4 -set-at 1 parked 1 -set-at 1 external 1 -set-at 3 enabled 1 -set global_en 0 -prove-skip 3 -prove awake 0 -falsify
sat -seq 3 -set-at 1 parked 1 -set-at 1 external 1 -set enabled 1 -set global_en 0 -prove-skip 2 -prove awake 1 -falsify
sat -seq 4 -set-at 1 parked 1 -set external 1 -set enabled 0 -prove-skip 3 -prove awake 1 -falsify
sat -seq 1 -prove enter 0 -falsify
sat -seq 3 -prove-skip 2 -prove arrival_ok 1 -verify
sat -seq 2 -prove-skip 1 -prove irq_ok 1 -verify -show window,irq_case,trap,fault,available,dropped,exception,jump,cause
sat -seq 2 -prove-skip 1 -prove irq_case 0 -falsify""")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--recording", type=Path)
    args = parser.parse_args()
    core, = verilog_files("min_strict", "aesccm")
    source = core.read_bytes()
    if args.recording:
        meta = json.loads((args.recording / "run.trace.json").read_text())
        if meta["core_sha256"] != hashlib.sha256(source).hexdigest():
            raise ValueError("recording and core source differ")
    build = HERE.parent / "build"
    build.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=build) as tmp:
        prove(Path(tmp), source)
    print("Passed WFI, pending and interrupt handoff checks", hashlib.sha256(source).hexdigest())
