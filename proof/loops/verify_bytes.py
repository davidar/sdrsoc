# SPDX-License-Identifier: MIT
"""Read the generated halfword maps back independently of objdump."""
import hashlib
import json
import re
import sys
from pathlib import Path


def verify(source, image, start, end, name="code"):
    if not 0 <= start < end <= len(image) or (start | end) & 1:
        raise ValueError("bad slice bounds")
    code = source.split(f"\n{name} i = ", 1)[1].splitlines()[0]
    for pc in range(start, end, 2):
        m = re.match(r"cond \(eqb i (\d+)\) (\d+) \(", code)
        if not m or 2 * int(m[1]) != pc or int(m[2]) != image[pc] + 256 * image[pc+1]:
            raise ValueError(f"generated halfword disagrees with binary at {pc:#x}")
        code = code[m.end():]
    if code != "0" + ")" * ((end-start)//2):
        raise ValueError("trailing data in generated code map")


if __name__ == "__main__":
    binary, src = map(Path, sys.argv[1:])
    image = binary.read_bytes()
    report = json.loads((src.parent / "loops.json").read_text())
    if report["sha256"] != hashlib.sha256(image).hexdigest():
        raise ValueError("image changed during proof generation")
    for site in report["sites"]:
        if "module" in site:
            verify((src / (site["module"] + ".antt")).read_text(), image,
                   int(site["entry"], 16), int(site["exit"], 16))
            if "tail_end" in site:
                source = (src / (site["module"] + ".antt")).read_text()
                verify(source, image, int(site["exit"], 16), int(site["tail_end"], 16), "tail")
                for call in site["calls"]:
                    pc = int(call["pc"], 16)
                    verify(source, image, pc, int(call["after"], 16), f"jal{pc:x}")
