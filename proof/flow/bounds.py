# SPDX-License-Identifier: MIT
"""Compute and independently check instruction budgets on linked RV32IMC code."""
import argparse
from collections import defaultdict, deque
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "loops"))
from generate import disassemble


# Each alternative replaces the current PC on an abstract continuation stack.
# Return removes it. A call leaves the return PC behind the callee.
RETURN = ((),)
ORDINARY = set("""add addi addi16sp addi4spn and andi auipc div divu lb lbu lh lhu li lui
    lw lwsp mul mulhu mulh mulhsu mv or ori rem remu sb sh sll slli slt slti sltiu sltu
    sra srai srl srli sub sw swsp xor xori nop fence""".split())


def alternatives(i):
    op, args = i.op, i.args
    after = i.pc + len(i.raw)
    if op in ORDINARY or (op in ("csrrc", "csrrs", "csrrw") and args[1] in ("mstatus", "mie", "mtvec", "mcause", "mepc")):
        return ((after,),)
    if op in ("beq", "bne", "bge", "blt", "bltu", "bgeu", "beqz", "bnez"):
        return ((after,), (int(args[-1], 16),))
    if op in ("j", "jal"):
        rd = ("x1" if op == "jal" else "x0") if len(i.raw) == 2 else args[0]
        target = int(args[-1], 16)
        if rd == "x0":
            return ((target,),)
        if rd == "x1":
            return ((target, after),)
    if (op == "jr" and args == ["x1"]) or (op == "jalr" and args == ["x0", "0(x1)"]):
        return RETURN
    return ()


def solve(graph, weights=None):
    """Least closed set of PCs with finite budgets. No loop unrolling."""
    parents = defaultdict(set)
    needs = {}
    ready = deque()
    for pc, choices in graph.items():
        if not choices:
            continue
        deps = {x for option in choices for x in option}
        needs[pc] = len(deps)
        if not deps:
            ready.append(pc)
        for x in deps:
            parents[x].add(pc)
    cost = {}
    while ready:
        pc = ready.popleft()
        weight = 1 if weights is None else weights[pc]
        cost[pc] = weight + max(sum(cost[x] for x in opt) for opt in graph[pc])
        for other in parents[pc]:
            needs[other] -= 1
            if needs[other] == 0:
                ready.append(other)
    return cost


def obligations(graph):
    """Find edges to cut to make the dependency graph acyclic, plus unknown exits."""
    active, seen = set(), set()
    holes = defaultdict(list)
    for root in sorted(graph):
        if root in seen:
            continue
        work = [(root, False)]
        while work:
            pc, leaving = work.pop()
            if leaving:
                active.remove(pc)
                continue
            if pc in seen:
                continue
            seen.add(pc)
            active.add(pc)
            work.append((pc, True))
            if not graph[pc]:
                holes[pc].append(("unsupported", None))
            for child in sorted({x for path in graph[pc] for x in path}, reverse=True):
                if child not in graph:
                    holes[pc].append(("missing", child))
                elif child in active:
                    holes[pc].append(("cycle", child))
                elif child not in seen:
                    work.append((child, False))
    return dict(holes)


def explain(code):
    graph = {pc: alternatives(i) for pc, i in code.items()}
    return {pc: [dict(kind=k, target=t, op=code[pc].op, symbol=code[pc].symbol)
                 for k, t in edges] for pc, edges in obligations(graph).items()}


def signed(value, bits):
    return value - ((value >> (bits-1)) << bits)


def decode(image, pc):
    """Independently reconstruct continuations from instruction bits for the checker."""
    if pc & 1 or not 0 <= pc < len(image)-1:
        return ()
    h = int.from_bytes(image[pc:pc+2], "little")
    if h & 3 != 3:
        fmt = (h >> 13, h & 3)
        def gather(order):
            return sum(((h >> b) & 1) << n for n, b in enumerate(order, 1))
        if fmt in ((1, 1), (5, 1)):
            dest = pc + signed(gather([3, 4, 5, 11, 2, 7, 6, 9, 10, 8, 12]), 12)
            return ((dest, pc+2),) if fmt[0] == 1 else ((dest,),)
        if fmt in ((6, 1), (7, 1)):
            dest = pc + signed(gather([3, 4, 10, 11, 2, 5, 6, 12]), 9)
            return ((pc+2,), (dest,))
        if fmt == (4, 2) and not (h & 124):
            return RETURN if h == 0x8082 else ()
        return ((pc+2,),)
    if pc+4 > len(image):
        return ()
    w = int.from_bytes(image[pc:pc+4], "little")
    op = w & 127
    if op == 0x73 and (w >> 12) & 7 in (1, 2, 3) and w >> 20 in (768, 772, 773, 833, 834):
        return ((pc+4,),)
    if op == 0x63:
        off = ((w >> 7) & 30) | ((w >> 20) & 2016) | ((w & 128) << 4) | ((w >> 31) << 12)
        return ((pc+4,), (pc+signed(off, 13),))
    if op == 0x6f:
        off = ((w >> 20) & 2046) | ((w >> 9) & 2048) | (w & 0xff000) | ((w >> 31) << 20)
        dest = pc+signed(off, 21)
        rd = (w >> 7) & 31
        return ((dest,),) if rd == 0 else ((dest, pc+4),) if rd == 1 else ()
    if op == 0x67:
        return RETURN if w == 0x8067 else ()
    return ((pc+4,),) if op in (3, 15, 19, 23, 35, 51, 55) else ()


def verify(image, cost):
    for pc, value in cost.items():
        choices = decode(image, pc)
        if not choices or type(value) is not int or value <= 0:
            raise ValueError(f"invalid budget at {pc:#x}")
        for path in choices:
            if any(x not in cost for x in path) or sum(cost[x] for x in path) >= value:
                raise ValueError(f"nondecreasing or unbounded continuation at {pc:#x}")


def linked(binary):
    prefix = os.getenv("RV", "riscv-none-elf-")
    elf = binary.with_suffix(".elf")
    image = binary.read_bytes()
    asm = subprocess.check_output([prefix+"objdump", "-d", "-M", "no-aliases,numeric", elf], text=True)
    code = {i.pc: i for i in disassemble(asm, image)}
    symbols = subprocess.check_output([prefix+"nm", "-n", "--defined-only", elf], text=True)
    entries = {int(a[0], 16): a[2] for row in symbols.splitlines()
               if len(a := row.split()) == 3 and a[1] in ("t", "T", "W", "w") and int(a[0], 16) in code}
    return image, code, entries


def analyse(binary):
    image, code, entries = linked(binary)
    graph = {pc: alternatives(i) for pc, i in code.items()}
    cost = solve(graph)
    for pc, choices in graph.items():
        if choices and choices != decode(image, pc):
            raise ValueError(f"decoder disagreement at {pc:#x}")
    verify(image, cost)
    return image, code, entries, cost


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("binary", type=Path)
    parser.add_argument("certificate", type=Path)
    args = parser.parse_args()
    image, code, entries, cost = analyse(args.binary)
    report = dict(sha256=hashlib.sha256(image).hexdigest(), instructions=len(code),
                  open_edges={hex(pc): items for pc, items in explain(code).items()},
                  entries={hex(pc): dict(name=name, bound=cost.get(pc)) for pc, name in entries.items()},
                  cost={hex(pc): value for pc, value in cost.items()})
    args.certificate.write_text(json.dumps(report, indent=2)+"\n")
    print(f"{len(cost)}/{len(code)} instruction sites, {len(entries.keys() & cost.keys())}/{len(entries)} text entries bounded")
