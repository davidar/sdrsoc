# SPDX-License-Identifier: MIT
"""Check observed stride contracts, loop exits and conditional instruction costs."""
import argparse
from collections import Counter
import json
from pathlib import Path
import struct

from audit import contexts, digest, load_trace, read_levels, validate_calls
from bounds import alternatives, analyse
from charges import factor, fees
from counters import accesses
from stride import loops

W = 1 << 32


def episode(row, cpu, stream, pos, state, mem):
    """Infer a local minimum stride from the loads, keeping it out of static bounds."""
    start = pos
    initial, limit = state[stream[start]]
    if initial is None or limit is None:
        raise ValueError("unknown register at loop entry")
    x = initial
    strides = []
    while True:
        tick = cpu[stream[pos]][0]
        if state[stream[pos]] != (x, limit):
            raise ValueError(f"cursor or limit disagreement at {tick}")
        active = (x < limit) == row["up"]
        if not active:
            if pos+1 >= len(stream) or cpu[stream[pos+1]][1] != row["exit"]:
                raise ValueError(f"missing loop exit at {tick}")
            break
        block = stream[pos+1:pos+5]
        if [cpu[i][1] for i in block] != [row[k] for k in ("load", "update", "jump", "header")]:
            raise ValueError(f"incomplete or incorrect loop trip at {tick}")
        load, update = block[:2]
        if load not in mem or mem[load][0] or cpu[load][3] != row["delta"]:
            raise ValueError(f"missing stride load at {tick}")
        delta = cpu[load][4]
        if not delta or delta != mem[load][3]:
            raise ValueError(f"invalid stride at {tick}")
        if (limit + delta > W if row["up"] else delta > limit):
            raise ValueError(f"unsafe stride range at {tick}")
        x += delta if row["up"] else -delta
        if cpu[update][3:] != (row["cursor"], x):
            raise ValueError(f"incorrect pointer update at {tick}")
        strides.append(delta)
        pos += 4
    distance = max(0, limit-initial if row["up"] else initial-limit+1)
    lo = min(strides, default=1)
    cap = (distance+lo-1)//lo
    if pos+1-start > 1+4*cap:
        raise ValueError("exceeded stride bound")
    return pos+1, dict(at=cpu[stream[start]][0], initial=initial, limit=limit, final=x,
                       trips=len(strides), minimum=min(strides, default=None),
                       maximum=max(strides, default=None), cap=cap)


def observations(rows, cpu, streams):
    mem = accesses(cpu)
    table = {r["header"]: r for r in rows}
    state, regs = {}, [0]+[None]*31
    for i, (_, pc, _, rd, value) in enumerate(cpu):
        if pc in table:
            r = table[pc]
            state[i] = regs[r["cursor"]], regs[r["bound"]]
        regs[rd] = value
    samples = {hex(pc): [] for pc in table}
    for stream in streams.values():
        n = 0
        while n < len(stream):
            pc = cpu[stream[n]][1]
            if pc in table:
                n, event = episode(table[pc], cpu, stream, n, state, mem)
                samples[hex(pc)].append(event)
            else:
                n += 1
    return samples


def replay(binary, folder):
    meta, _, end = load_trace(folder/"run.trace")
    if digest(binary) != meta["firmware"] or any(
            digest(folder/name) != meta["files"][name] for name in ("cpu.bin", "irq.trace")):
        raise ValueError("recording mismatch")
    image, code, entries, old = analyse(binary)
    cpu = list(struct.iter_unpack("<5I", (folder/"cpu.bin").read_bytes()))
    _, jumps, _ = read_levels(folder/"irq.trace", end)
    streams, _ = contexts(cpu, jumps)
    rows = list(loops(code))
    samples = observations(rows, cpu, streams)
    cost = factor({pc: alternatives(i) for pc, i in code.items()}, [(r["header"], r["load"]) for r in rows])
    conditional = {pc: name for pc, name in entries.items() if pc not in old}
    calls = validate_calls(image, conditional, cost, cpu, streams, fees(image, cost))
    for data in calls.values():
        data["base"] = data.pop("budget")
    return dict(sha256=meta["firmware"], calls=calls, samples=samples)


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    for name in ("binary", "folder", "output"):
        p.add_argument(name, type=Path)
    args = p.parse_args()
    data = replay(args.binary, args.folder)
    args.output.write_text(json.dumps(data, indent=2)+"\n")
    for pc, visits in data["samples"].items():
        print(pc, len(visits), "entries, repeats", dict(Counter(v["trips"] for v in visits)))
    calls = list(data["calls"].values())
    print(len(calls), "conditional entries,", sum(c["completed"] for c in calls), "returns,",
          sum(c["incomplete"] for c in calls), "incomplete")
    raise SystemExit(not calls or any(c["incomplete"] for c in calls))
