# SPDX-License-Identifier: MIT
"""Validate continuation budgets on retired instructions and account for observed delays."""
import argparse
from bisect import bisect_right
from collections import Counter
import json
from pathlib import Path
import struct
import sys

from bounds import analyse, decode, explain, alternatives

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "observe"))
from interrupts import read_levels
from joint import digest, load_trace
from scheduler import replay


def contexts(cpu, jumps):
    """Split the interleaved PC stream at actual interrupt requests and MRET."""
    streams = {0: []}
    stack = [0]
    pending = iter(sorted(jumps))
    interrupt = next(pending, None)
    owners = []
    for index, (t, _, word, _, _) in enumerate(cpu):
        while interrupt is not None and interrupt <= t:
            stack.append(interrupt)
            streams[interrupt] = []
            interrupt = next(pending, None)
        owners.append(stack[-1])
        streams[stack[-1]].append(index)
        if word == 0x30200073:
            if len(stack) == 1:
                raise ValueError(f"MRET without interrupt at {t}")
            stack.pop()
    return streams, owners


def check_call(image, cost, cpu, stream, start, link, charges=None, counts=None):
    """Require the observed successors to follow the return stack to its end."""
    root = cpu[stream[start]][1]
    stack = [root]
    length, budget = 0, cost[root]
    while length < budget:
        length += 1
        pos = start + length
        if pos >= len(stream):
            return None
        tick, pc, *_ = cpu[stream[pos-1]]
        after = cpu[stream[pos]][1]
        if stack.pop() != pc:
            raise ValueError(f"unexpected PC at {tick}")
        options = decode(image, pc)
        if options == ((),):
            if after != (stack[-1] if stack else link):
                raise ValueError(f"unexpected return at {tick} from {pc:#x} to {after:#x}")
            if not stack:
                return length
        else:
            choice = next((x for x in options if x[0] == after), None)
            if choice is None:
                raise ValueError(f"unexpected edge at {tick} from {pc:#x} to {after:#x}")
            if charges and (pc, after) in charges:
                budget += charges[pc, after]
                if counts is not None:
                    counts[f"{pc:#x}->{after:#x}"] += 1
            stack.extend(reversed(choice))
    raise ValueError(f"exceeded instruction budget at {root:#x}")


def validate_calls(image, entries, cost, cpu, streams, charges=None):
    returns = {}
    link = None
    for index, (_, pc, _, rd, value) in enumerate(cpu):
        if pc in entries and pc in cost:
            returns[index] = link
        if rd == 1:
            link = value & ~1
    calls = {}
    for stream in streams.values():
        for n, index in enumerate(stream):
            if index not in returns:
                continue
            pc = cpu[index][1]
            entry = calls.setdefault(hex(pc), dict(name=entries[pc], budget=cost[pc], observed=0,
                                                    completed=0, incomplete=0))
            counts = Counter()
            length = None if returns[index] is None else check_call(
                image, cost, cpu, stream, n, returns[index], charges, counts)
            if length is None:
                entry["incomplete"] += 1
            else:
                if charges is not None:
                    entry.setdefault("traversals", Counter()).update(counts)
                    if length > entry["observed"]:
                        entry["longest"] = dict(at=cpu[index][0], edges=counts)
                entry["completed"] += 1
                entry["observed"] = max(length, entry["observed"])
    return calls


def spans(events, end):
    pending = {}
    for e in events:
        if e.kind == "accept":
            pending[e.key] = e.clock
        else:
            yield pending.pop(e.key), e.clock, True
    for start in pending.values():
        yield start, end, False


def account(cpu, owners, starts, entries, cost, events, end):
    """Assign each gap to its preceding retired PC, without charging callers twice."""
    return account_spans(cpu, owners, starts, entries, cost, spans(events, end), end)


def account_spans(cpu, owners, starts, entries, cost, intervals, end):
    index = {r[0]: i for i, r in enumerate(cpu)}
    windows = []
    for start, stop, complete in intervals:
        counts, interrupted = Counter(), 0
        for i in range(index[start], index[stop] if complete else len(cpu)):
            t, pc, *_ = cpu[i]
            delta = (cpu[i+1][0] if i+1 < len(cpu) else end) - t
            pos = bisect_right(starts, pc)-1
            if pos < 0:
                raise ValueError(f"unmapped PC {pc:#x}")
            counts[starts[pos]] += delta
            if owners[i]:
                interrupted += delta
        if sum(counts.values()) != stop-start:
            raise ValueError("missing clocks in accounting")
        windows.append(dict(start=start, end=stop, complete=complete, clocks=stop-start,
                            interrupt_context=interrupted,
                            routines=[dict(pc=hex(p), name=entries[p], clocks=n, budget=cost.get(p))
                                      for p, n in counts.most_common()]))
    return sorted(windows, key=lambda w: w["clocks"], reverse=True)


def annotate(windows, code, cpu, streams):
    """Match an executed alternative to its static obligations, across interrupt gaps."""
    holes = explain(code)
    hits = []
    for stream in streams.values():
        for i, j in zip(stream, stream[1:]):
            tick, pc, *_ = cpu[i]
            if pc not in holes:
                continue
            dest = cpu[j][1]
            for n, item in enumerate(holes[pc]):
                if item["kind"] == "unsupported" or any(
                        path and path[0] == dest and item["target"] in path
                        for path in alternatives(code[pc])):
                    hits.append((tick, (pc, n, dest)))
    hits.sort()
    times = [t for t, _ in hits]
    for w in windows:
        lo = bisect_right(times, w["start"]-1)
        hi = bisect_right(times, w["end"]-1)
        counts = Counter(k for _, k in hits[lo:hi])
        w["open_edges"] = [dict(holes[pc][n], pc=hex(pc), successor=hex(dest), count=count)
                           for (pc, n, dest), count in counts.most_common()]


def analyse_run(binary, folder, batch):
    meta, _, end = load_trace(folder / "run.trace")
    if digest(binary) != meta["firmware"]:
        raise ValueError("firmware mismatch")
    for name in ("cpu.bin", "irq.trace"):
        if digest(folder / name) != meta["files"][name]:
            raise ValueError(f"changed {name}")
    image, code, entries, cost = analyse(binary)
    cpu = list(struct.iter_unpack("<5I", (folder / "cpu.bin").read_bytes()))
    _, jumps, _ = read_levels(folder / "irq.trace", end)
    streams, owners = contexts(cpu, jumps)
    calls = validate_calls(image, entries, cost, cpu, streams)
    events = []
    schedule = replay(folder, batch, 120000, events)
    if schedule["polls"] is None:
        raise ValueError("need a dispatch proof with notification sites")
    windows = account(cpu, owners, sorted(entries), entries, cost, events, end)
    delays = schedule["delays"]
    waits = delays["unfinished"] + ([delays["worst"]] if delays["worst"] else [])
    parts = [p for w in waits for p in w["parts"]]
    spans_by_time = {(p["start"], p["end"]) for p in parts}
    detail = account_spans(cpu, owners, sorted(entries), entries, cost,
                           ((a, b, b != end) for a, b in sorted(spans_by_time)), end)
    annotate(windows + detail, code, cpu, streams)
    by_time = {(w["start"], w["end"]): w for w in detail}
    for p in parts:
        p["execution"] = by_time[p["start"], p["end"]]
    return dict(delays=delays, sha256=meta["firmware"], calls=calls, polls=schedule["polls"], windows=windows)


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    for name in ("binary", "folder", "batch", "report"):
        p.add_argument(name, type=Path)
    args = p.parse_args()
    result = analyse_run(args.binary, args.folder, args.batch)
    args.report.write_text(json.dumps(result, indent=2)+"\n")
    counts = list(result["calls"].values())
    print(len(counts), "bounded entries,", sum(c["completed"] for c in counts), "returns checked,",
          sum(c["incomplete"] for c in counts), "incomplete")
    if result["windows"]:
        print("Longest interval", result["windows"][0]["clocks"], "clocks")
        for item in result["windows"][0]["routines"][:5]:
            print(item["clocks"], item["name"])
        for edge in result["windows"][0]["open_edges"][:5]:
            print(edge["count"], edge["kind"], edge["pc"], edge["successor"], edge["symbol"])
    raise SystemExit(not counts or any(c["incomplete"] for c in counts) or result["polls"]["status"] != "ok")
