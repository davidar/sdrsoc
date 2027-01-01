# SPDX-License-Identifier: MIT
"""Observe wake and service independently of whether an interrupt is enabled."""
import argparse
from bisect import bisect_right
from collections import Counter
import json
from pathlib import Path
import struct

from joint import digest, load_trace
from monitor import Event, backlog, check

READY, ARMED, LINE, PENDING, ENABLED, GLOBAL, WFI, WAKE, JUMP = (1 << i for i in range(9))


def read_levels(path, end):
    levels, jumps = {}, {}
    prior = -1
    for line in path.read_text().splitlines():
        tick, flags, code = map(int, line.split())
        if not prior < tick < end or not 0 <= flags < 512:
            raise ValueError(f"invalid state at {tick}")
        if flags & JUMP:
            if code not in (3, 7, 11):
                raise ValueError(f"invalid interrupt at {tick}")
            jumps[tick] = code
        elif code:
            raise ValueError("cause without interrupt")
        levels[tick] = flags
        prior = tick
    if 0 not in levels:
        raise ValueError("missing initial state")
    ticks = list(levels)

    def at(t):
        if not 0 <= t < end:
            raise ValueError("outside trace")
        return levels[ticks[bisect_right(ticks, t)-1]]

    return levels, jumps, at


def replay(folder, batch, limit):
    proof = json.loads((batch / "proj/batch.json").read_text())
    meta, rows, end = load_trace(folder / "run.trace")
    if proof["sha256"] != meta["firmware"]:
        raise ValueError("wrong firmware")
    for name in ("cpu.bin", "irq.trace"):
        if digest(folder / name) != meta["files"][name]:
            raise ValueError(f"changed {name}")
    boot = next(r.clock for r in rows if r.run and not r.reset)
    if any(r.reset or not r.run for r in rows if r.clock >= boot):
        raise ValueError("need one uninterrupted boot")
    levels, jumps, at = read_levels(folder / "irq.trace", end)

    # Between adjacent transitions shifted by the pipeline delays the
    # predicates are constant. Check each interval at its left boundary.
    boundaries = {t-d for t in levels for d in range(4)} | {boot}
    for t in sorted(boundaries):
        if t < boot or t+3 >= end:
            continue
        if at(t) & (READY | ARMED) == READY | ARMED and not at(t+1) & LINE:
            raise ValueError(f"missing IRQ line after {t}")
        if bool(at(t) & LINE) != bool(at(t+2) & PENDING):
            raise ValueError(f"pending bit disagrees at {t+2}")
        if at(t) & LINE and at(t+2) & ENABLED and not at(t+3) & WAKE:
            raise ValueError(f"missing wake after {t}")
    for t, code in jumps.items():
        if code == 11 and at(t) & (PENDING | ENABLED | GLOBAL) != PENDING | ENABLED | GLOBAL:
            raise ValueError(f"ineligible external interrupt at {t}")

    path = proof["observe"]["restore"]
    cpu = list(struct.iter_unpack("<5I", (folder / "cpu.bin").read_bytes()))
    notify = proof["observe"]["notify"]
    queue, event = proof["observe"]["queue"], int(proof["event"], 16)
    regs = [0]*32
    requests, restored, sleeping = [], [], set()
    repeat = proof["observe"]["requeue"]
    again = repeat["route"]
    outstanding = parsing = None
    parser_times, renewals = [], []
    previous = -1
    for i, (t, pc, ins, rd, value) in enumerate(cpu):
        if pc == proof["observe"]["copy"][0] and value & 256 and outstanding is None:
            outstanding = t
            renewals.append(Event(t, 0, "accept", t, limit))
        if pc == repeat["call"]:
            if outstanding is None or parsing is not None or not 1 <= regs[11] <= 64:
                raise ValueError(f"unexpected parser call at {t}")
            parsing = t
        if pc == again[0]:
            if parsing is None or cpu[i-1][0] < parsing:
                raise ValueError(f"unexpected parser return at {t}")
            parser_times.append(t-parsing)
            parsing = None
            part = cpu[i:i+len(again)]
            if [r[1] for r in part] != again:
                raise ValueError(f"outside requeue route at {t}")
            args = regs.copy()
            for _, _, _, dest, data in part[:-1]:
                args[dest] = data
            if args[10:12] != [queue, event]:
                raise ValueError(f"incorrect requeue arguments at {t}")
            renewals.append(Event(part[-1][0], 0, "reply", outstanding, outcome="requested"))
            outstanding = None
        if pc == notify[0] and regs[8] & 0xc0000:
            part = cpu[i:i+len(notify)]
            if [r[1] for r in part] != notify:
                raise ValueError(f"outside mailbox interrupt path at {t}")
            args = regs.copy()
            for _, _, _, dest, data in part[:-1]:
                args[dest] = data
            if args[10:12] != [queue, event]:
                raise ValueError(f"incorrect queue arguments at {t}")
            if regs[8] & 0x40000 and at(part[-1][0]) & ARMED:
                raise ValueError(f"mailbox mask still enabled at {t}")
            requests.append(part[-1][0]-t)
        if not previous < t < end or rd >= 32 or (not rd and value):
            raise ValueError(f"invalid CPU row at {t}")
        previous = t
        regs[rd] = value
        if ins != 0x10500073:
            continue
        if pc != path[0] or at(t) & (WFI | WAKE) != WFI | WAKE:
            raise ValueError(f"outside idle WFI contract at {t}")
        part = cpu[i:i+len(path)]
        if [r[1] for r in part] != path or part[2][3:] != (10, 8):
            raise ValueError(f"outside interrupt restore route at {t}")
        after = part[-1][0]+1
        if not at(after) & GLOBAL or bool(at(after) & ENABLED) != bool(at(t) & ENABLED):
            raise ValueError(f"incorrect interrupt restore after {t}")
        sleeping.add(t)
        restored.append(after-t)

    services = [r.clock for r in rows if r.read & 2]
    events = backlog({t: bool(bits & READY) for t, bits in levels.items()}, services, end, limit)
    modes = Counter()
    waits = {}
    for event in events:
        if event.kind == "accept":
            bits = at(event.clock)
            mode = "masked" if not bits & ARMED else "sleep" if bits & WFI else "running"
            modes[mode] += 1
            if mode == "sleep" and bits & ENABLED and event.clock+4 < end:
                if not any(event.clock+d in sleeping for d in range(5)):
                    raise ValueError(f"WFI did not retire after {event.clock}")
        else:
            waits[mode] = max(waits.get(mode, 0), event.clock-event.key)
    return dict(service=check(events, end), starts=dict(modes), worst_by_mode=waits,
                requeue=check(renewals, end), worst_parser=max(parser_times, default=None),
                external=sum(c == 11 for c in jumps.values()), restored=len(restored),
                worst_restore=max(restored, default=None), notifications=len(requests),
                worst_notify=max(requests, default=None))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path)
    parser.add_argument("batch", type=Path)
    parser.add_argument("--limit", type=int, default=120000)
    args = parser.parse_args()
    report = replay(args.folder, args.batch, args.limit)
    print(json.dumps(report, indent=2))
    raise SystemExit(any(report[key]["status"] != "ok" for key in ("service", "requeue")))
