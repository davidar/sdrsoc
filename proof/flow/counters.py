# SPDX-License-Identifier: MIT
"""Replay the memory premises of spend.py against every occurrence of the branch."""
import argparse
import json
from pathlib import Path
import struct

from audit import check_call, contexts, digest, load_trace, read_levels
from bounds import analyse, decode, signed, RETURN
from spend import candidates, prove


def accesses(cpu):
    """Recover effective byte addresses from expanded RV32 words before writeback."""
    regs = [None]*32
    regs[0] = 0
    mem = {}
    for i, (tick, _, w, rd, value) in enumerate(cpu):
        op = w & 127
        if op in (3, 35):
            write = op == 35
            size = 1 << ((w >> 12) & 3)
            imm = ((w >> 20) & 0xfe0) | ((w >> 7) & 31) if write else w >> 20
            base = regs[(w >> 15) & 31]
            data = regs[(w >> 20) & 31] if write else value
            if base is None or size > 4 or (not write and rd != (w >> 7) & 31):
                raise ValueError(f"unknown memory access at {tick}")
            addr = (base + signed(imm, 12)) & 0xffffffff
            if addr % size:
                raise ValueError(f"misaligned access at {tick}")
            mem[i] = write, addr, size, None if data is None else data % (1 << (size*8))
        if rd >= 32 or (not rd and value):
            raise ValueError(f"invalid writeback at {tick}")
        regs[rd] = value
    return mem


def stable(mem, start, stop, addr, size, allowed):
    for i in range(start, stop):
        if i not in mem or i in allowed:
            continue
        write, dest, width, _ = mem[i]
        if write and addr < dest+width and dest < addr+size:
            raise ValueError(f"intervening write at sample {i} overlaps {addr:#x}")


def witness(cpu, mem, indices, site):
    reads, store = site["reads"], site["store"]
    size = site["bits"]//8
    addr = first = value = None
    allowed = set()
    for i in indices:
        pc = cpu[i][1]
        if pc not in reads and pc != store:
            continue
        if i not in mem:
            raise ValueError(f"no access at {cpu[i][0]}")
        write, dest, width, data = mem[i]
        if data is None or width != size or write != (pc == store) or (addr is not None and addr != dest):
            raise ValueError(f"changed counter location at {cpu[i][0]}")
        addr = dest
        if write:
            allowed.add(i)
        elif value is None:
            first = data
        elif value != data:
            raise ValueError(f"incoherent counter at {cpu[i][0]}")
        value = data
    if first is None or not value < first:
        raise ValueError(f"missing strict decrease at {cpu[indices[0]][0]}")
    stable(mem, indices[0], indices[-1]+1, addr, size, allowed)
    return addr, first, value


def prefix(image, site, cpu, stream, pos):
    """Follow a taken edge through its caller's PC interval and nested direct calls."""
    tail, calls = [], []
    while pos+1 < len(stream):
        pc = cpu[stream[pos]][1]
        if not tail:
            if pc == site["call"]:
                return pos, calls
            if pc not in site["route"]:
                return None, calls
        after = cpu[stream[pos+1]][1]
        paths = decode(image, pc)
        if paths == RETURN:
            if not tail:
                return None, calls
            expected, root, start = tail.pop()
            if not tail:
                calls.append((hex(root), pos-start))
            if after != expected:
                raise ValueError(f"wrong nested return at {pc:#x}")
        else:
            path = next((x for x in paths if x[0] == after), None)
            if not path:
                raise ValueError(f"unresolved prefix at {pc:#x}")
            if len(path) == 2:
                tail.append((path[1], path[0], pos))
        pos += 1
    raise ValueError("truncated loop prefix")


def audit_site(image, cost, site, cpu, streams, mem):
    runs = []
    for stream in streams.values():
        branches = {n for n, i in enumerate(stream) if cpu[i][1] == site["branch"]}
        expected = None
        for pos, i in enumerate(stream):
            if cpu[i][1] != site["call"]:
                continue
            if pos+1 >= len(stream) or cpu[stream[pos+1]][1] != site["callee"]:
                raise ValueError("missing direct call")
            length = check_call(image, cost, cpu, stream, pos+1, site["branch"])
            if length is None or pos+length+2 >= len(stream):
                raise ValueError("truncated call or branch")
            end = pos+length+1
            branches.remove(end)
            after = cpu[stream[end+1]][1]
            if expected is not None and expected != pos:
                raise ValueError("reentrant call within prefix")
            budget = site["round_cost"]
            if expected == pos and budget:
                fixed = end-last
                for root, count in calls:
                    if root in budget["calls"]:
                        fixed -= count
                        run["open_max"][root] = max(run["open_max"].get(root, 0), count)
                if not 0 < fixed <= budget["fixed"]:
                    raise ValueError(f"instruction accounting mismatch at {cpu[i][0]}")
                run["fixed_max"] = max(run["fixed_max"], fixed)
            if after != site["target"]:
                if (after,) not in decode(image, site["branch"]):
                    raise ValueError("invalid branch destination")
                expected = None
                continue
            addr, before, value = witness(cpu, mem, stream[pos:end+1], site)
            if expected == pos:
                if (addr, before) != (run["address"], run["final"]):
                    raise ValueError(f"counter changed between iterations at {cpu[i][0]}")
                stable(mem, previous+1, i, addr, site["bits"]//8, set())
            else:
                run = dict(address=addr, start=cpu[i][0], initial=before, traversals=0,
                           open_max={}, fixed_max=0, drops={})
                runs.append(run)
            drop = str(before-value)
            run["drops"][drop] = run["drops"].get(drop, 0)+1
            previous, last = stream[end], end
            run.update(end=cpu[previous][0], final=value, traversals=run["traversals"]+1)
            expected, calls = prefix(image, site, cpu, stream, end+1)
        if branches:
            raise ValueError(f"branch without matching call at {cpu[stream[min(branches)]][0]}")
    return runs


def replay(binary, folder):
    meta, _, end = load_trace(folder/"run.trace")
    if digest(binary) != meta["firmware"] or any(
            digest(folder/name) != meta["files"][name] for name in ("cpu.bin", "irq.trace")):
        raise ValueError("recording mismatch")
    image, code, _, cost = analyse(binary)
    cpu = list(struct.iter_unpack("<5I", (folder/"cpu.bin").read_bytes()))
    _, jumps, _ = read_levels(folder/"irq.trace", end)
    streams, _ = contexts(cpu, jumps)
    mem = accesses(cpu)
    result = []
    for candidate in candidates(code, cost):
        try:
            row, _ = prove(code, candidate)
        except OverflowError:
            continue
        if row["status"] == "decreases":
            runs = audit_site(image, cost, row, cpu, streams, mem)
            result.append(dict(row, runs=runs, taken=sum(r["traversals"] for r in runs)))
    return dict(sha256=meta["firmware"], sites=result)


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    for name in ("binary", "folder", "output"):
        p.add_argument(name, type=Path)
    args = p.parse_args()
    data = replay(args.binary, args.folder)
    args.output.write_text(json.dumps(data, indent=2)+"\n")
    for site in data["sites"]:
        print(hex(site["branch"]), site["taken"], "taken,", len(site["runs"]), "runs, longest",
              max(site["runs"], key=lambda r: r["traversals"], default=None))
    raise SystemExit(not any(s["taken"] for s in data["sites"]))
