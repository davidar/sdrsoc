# SPDX-License-Identifier: MIT
"""Replay dispatcher order and service against linked PCs and observed FIFO pops."""
import argparse
from copy import deepcopy
from collections import Counter
from dataclasses import dataclass, field
import json
from pathlib import Path
import struct

from joint import digest, load_trace
from monitor import Event, check


@dataclass
class Work:
    address: int
    start: int
    ahead: int
    dispatch: int | None = None
    # Identify dispatches by enqueue clock. The same address can be
    # queued again while its previous invocation is still running.
    predecessors: tuple = ()
    running: int | None = None
    parts: list = field(default_factory=list)

    def charge(self, tick, kind, blocker):
        begin = self.parts[-1]["end"] if self.parts else self.start
        if tick < begin:
            raise ValueError("non-monotone queue clock")
        self.parts.append(dict(kind=kind, start=begin, end=tick, clocks=tick-begin,
                               event=hex(blocker.address), enqueue=blocker.start))

    def report(self):
        return dict(event=hex(self.address), enqueue=self.start, ahead=len(self.predecessors),
                    clocks=self.parts[-1]["end"]-self.start, parts=self.parts)



class Queue:
    """One FIFO. A popped event may be queued again before its callback ends."""
    def __init__(self, limit):
        self.limit = limit
        self.pending = []
        self.selected = None
        self.active = None
        self.wait = []
        self.returns = []
        self.counts = Counter()
        self.ahead = Counter()
        self.intervals = []
        self.delays = []

    def outstanding(self):
        return ([self.selected] if self.selected else []) + self.pending

    def delays_at(self, end):
        unfinished = []
        outstanding = self.outstanding()
        for item in outstanding:
            w = deepcopy(item)
            w.charge(end, "running" if self.active else "dispatch", self.active or outstanding[0])
            unfinished.append(w.report())
        running = None
        if self.active:
            running = dict(event=hex(self.active.address), enqueue=self.active.start,
                           start=self.active.dispatch, clocks=end-self.active.dispatch)
        return dict(running=running, worst=max(self.delays, key=lambda r: r["clocks"], default=None),
                    unfinished=unfinished, maxima={kind: max(
                        (p["clocks"] for r in self.delays for p in r["parts"] if p["kind"] == kind),
                        default=None) for kind in ("residual", "handler", "dispatch")})


    def change(self, tick, address, queued, remove=False):
        item = next((w for w in self.pending if w.address == address), None)
        if not address or queued != int(item is not None):
            raise ValueError(f"queue membership mismatch at {tick}")
        if remove:
            if item:
                self.pending.remove(item)
                self.wait.append(Event(tick, 0, "reply", item.start, outcome="cancelled"))
            return
        if item:
            self.counts["duplicates"] += 1
            return
        w = Work(address, tick, len(self.pending))
        w.predecessors = tuple(item.start for item in self.outstanding())
        if self.active:
            w.running = self.active.start
        self.ahead[w.ahead] += 1
        self.pending.append(w)
        self.wait.append(Event(tick, 0, "accept", tick, self.limit))

    def pop(self, tick, address):
        if self.selected or self.active:
            raise ValueError(f"overlapping dispatch at {tick}")
        if address != (self.pending[0].address if self.pending else 0):
            raise ValueError(f"wrong queue head at {tick}")
        if address:
            self.selected = self.pending.pop(0)

    def start(self, tick, address):
        w = self.selected
        if not w or w.address != address:
            raise ValueError(f"wrong dispatcher argument at {tick}")
        for item in self.outstanding():
            if item is not w and w.start not in item.predecessors:
                raise ValueError("later work overtook a queued event")
            item.charge(tick, "dispatch", w)
        self.delays.append(w.report())
        self.selected, self.active = None, w
        w.dispatch = tick
        self.wait.append(Event(tick, 0, "reply", w.start, outcome="selected"))
        self.returns.append(Event(tick, 0, "accept", tick, self.limit))
        self.counts["dispatches"] += 1

    def finish(self, tick):
        if not self.active:
            raise ValueError(f"return without dispatch at {tick}")
        w = self.active
        self.returns.append(Event(tick, 0, "reply", w.dispatch, outcome="returned"))
        self.intervals.append((tick - w.dispatch, w.address, w.dispatch))
        for item in self.outstanding():
            item.charge(tick, "residual" if item.running == w.start else "handler", w)
        self.active = None


def replay(folder, batch, limit, poll_events=None):
    proof = json.loads((batch / "proj/batch.json").read_text())
    meta, rows, end = load_trace(folder / "run.trace")
    cpu = folder / "cpu.bin"
    if meta["firmware"] != proof["sha256"] or digest(cpu) != meta["files"]["cpu.bin"]:
        raise ValueError("mismatched firmware or CPU recording")
    boot = next(x.clock for x in rows if x.run and not x.reset)
    if any(r.reset or not r.run for r in rows if r.clock >= boot):
        raise ValueError("need one uninterrupted boot")
    cfg = proof["observe"]
    target = int(proof["event"], 16)
    path = cfg["path"]
    q = Queue(limit)
    regs = [0]*32
    loads, starts, stores = [], [], []
    # A later put can coalesce with a queued event, but a callback that
    # has already been popped cannot discharge a new request.
    waiting, selected, polls = [], [], []
    steps = list(struct.iter_unpack("<5I", cpu.read_bytes()))
    previous = -1
    for n, (tick, pc, _, rd, value) in enumerate(steps):
        if not previous < tick < end or rd >= 32 or (not rd and value):
            raise ValueError(f"invalid CPU sample at {tick}")
        previous = tick
        if "notify" in cfg and pc == cfg["notify"][-1] and regs[10:12] == [cfg["queue"], target]:
            waiting.append(tick)
            polls.append(Event(tick, 0, "accept", tick, limit))
        if pc in (cfg["put"], cfg["remove"]) and regs[9] == cfg["queue"]:
            if rd != 15:
                raise ValueError(f"missing membership load at {tick}")
            q.change(tick, regs[8], value, pc == cfg["remove"])
        elif pc == cfg["pop"] and regs[8] == cfg["queue"]:
            if rd != 9:
                raise ValueError(f"missing head load at {tick}")
            q.pop(tick, value)
            if value == target:
                selected, waiting = waiting, []
        elif pc == path[0]:
            q.start(tick, regs[10])
            if regs[10] == target:
                starts.append(n)
        elif pc == cfg["resume"]:
            q.finish(tick)
        elif pc == path[-1]:
            if rd != 14:
                raise ValueError(f"missing mailbox result at {tick}")
            if selected and q.active and q.active.address == target:
                polls.extend(Event(tick, 0, "reply", key, outcome="polled") for key in selected)
                selected = []
            if value & 256:
                loads.append((tick, value))
        elif pc == cfg["copy"][4]:
            # The core exposes the expanded SB, with source x14 and base x13.
            if steps[n][2] != 0x00e68023:
                raise ValueError(f"unexpected copy instruction at {tick}")
            stores.append((n, regs[13], regs[14] & 255))
        regs[rd] = value

    if poll_events is not None:
        poll_events.extend(polls)

    expected = [(r.clock+1, (r.spinel & 255) | 256 | ((r.spinel & 256) << 1))
                for r in rows if r.read & 2]
    if loads != expected:
        raise ValueError("mailbox loads and FIFO pops disagree")
    gaps, elapsed, copies, sizes = [], [], [], Counter()
    for n in starts:
        segment = steps[n:n+len(path)]
        if [row[1] for row in segment] != path:
            raise ValueError(f"outside uninterrupted proof path at {steps[n][0]}")
        if segment[2][3:] != (15, path[4]):
            raise ValueError("unexpected callback pointer")
        gaps.extend(b[0]-a[0] for a, b in zip(segment, segment[1:]))
        elapsed.append(segment[-1][0]-segment[0][0])
        if segment[19][3] != 2:
            raise ValueError("missing stack pointer adjustment")
        base = segment[19][4]
        size = 0
        while size < 64:
            index = n + 26 + 7*size
            if index >= len(steps):
                raise ValueError("incomplete receive batch")
            value = steps[index][4]
            block = cfg["copy"] if value & 256 else cfg["copy"][:3]
            if [r[1] for r in steps[index:index+len(block)]] != block:
                raise ValueError(f"outside receive loop at {steps[index][0]}")
            if not value & 256:
                break
            copies.append((index+4, (base+size) % 2**32, value & 255))
            size += 1
        sizes[size] += 1
    if copies != stores or len(copies) != len(loads):
        raise ValueError("stack stores and valid mailbox reads disagree")
    durations = {}
    for clocks, addr, start in q.intervals:
        if clocks > durations.get(hex(addr), {}).get("clocks", 0):
            durations[hex(addr)] = dict(clocks=clocks, start=start)
    return dict(delays=q.delays_at(end), polls=check(polls, end) if "notify" in cfg else None,
                counts=dict(q.counts), ahead=dict(q.ahead), waits=check(q.wait, end),
                returns=check(q.returns, end), longest=durations, visits=len(starts),
                valid_loads=len(loads), batch_sizes=dict(sizes), worst_gap=max(gaps, default=None),
                worst_first_read=max(elapsed, default=None))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path)
    parser.add_argument("batch", type=Path)
    parser.add_argument("--limit", type=int, default=120000)
    args = parser.parse_args()
    report = replay(args.folder, args.batch, args.limit)
    print(json.dumps(report, indent=2))
    raise SystemExit(not (report["visits"] and report["valid_loads"]
                          and (report["polls"] is None or report["polls"]["status"] == "ok")
                          and all(report[k]["status"] == "ok" for k in ("waits", "returns"))
                          and set(report["waits"]["outcomes"]) == {"selected"}))
