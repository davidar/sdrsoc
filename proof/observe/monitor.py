# SPDX-License-Identifier: MIT
"""Deadline checks over one ordered trace. No hardware-specific matching here."""
from collections import Counter
from dataclasses import dataclass


@dataclass(frozen=True)
class Event:
    clock: int
    epoch: int
    kind: str                  # accept, reply, reset, assumption
    key: int | None = None
    limit: int | None = None   # inclusive offset for accept
    outcome: str = ""


def check(events, end):
    """end is the first unobserved clock. Keys must be unique within an epoch."""
    epoch = 0
    last = -1
    pending = {}
    seen = set()
    counts = Counter()
    outcomes = Counter()
    issues = []
    worst = None

    def issue(reason, e):
        issues.append((reason, e))
        counts[reason] += 1

    for e in events:
        if not 0 <= e.clock < end or e.clock < last:
            raise ValueError(f"outside ordered trace {e}")
        last = e.clock
        if e.kind == "reset":
            if e.epoch != epoch + 1:
                raise ValueError(f"bad reset {e}")
            epoch = e.epoch
            seen.clear()
        elif e.epoch != epoch:
            issue("wrong_epoch", e)
            continue
        if e.kind in ("reset", "assumption"):
            for req in pending.values():
                issue("timeout" if req.clock + req.limit < e.clock else e.kind, req)
            pending.clear()
        elif e.key is None:
            raise ValueError(f"missing identity {e}")
        elif e.kind == "accept":
            if e.limit is None or e.limit < 0:
                raise ValueError(f"invalid deadline {e}")
            if e.key in seen:
                issue("reused_id", e)
                continue
            seen.add(e.key)
            counts["accepted"] += 1
            pending[e.key] = e
        elif e.kind == "reply":
            req = pending.pop(e.key, None)
            if req is None:
                issue("unmatched", e)
                continue
            elapsed = e.clock - req.clock
            worst = max(worst or 0, elapsed)
            if elapsed > req.limit:
                issue("late", req)
            if not e.outcome:
                issue("missing_outcome", e)
            outcomes[e.outcome] += 1
        else:
            raise ValueError(e)

    for req in pending.values():
        issue("timeout" if req.clock + req.limit < end else "truncated", req)
    counts.setdefault("accepted", 0)
    status = "issues" if issues else "ok" if counts["accepted"] else "unexercised"
    return dict(status=status, counts=dict(counts), outcomes=dict(outcomes),
                worst=worst, first=str(issues[0]) if issues else None)


def backlog(levels, completions, end, limit):
    """A continuously asserted work signal renews its deadline after every service.

    levels contains the initial state and all pre-edge changes. A completion
    consumes one unit. A falling level alone cannot cancel pending work.
    """
    if not levels or 0 not in levels or not end > 0:
        raise ValueError("missing initial work level")
    ticks = set(levels) | set(completions)
    if len(set(completions)) != len(completions) or min(ticks) < 0 or max(ticks) >= end:
        raise ValueError("invalid service clocks")
    done = set(completions)
    ticks.update(t+1 for t in done if t+1 < end)
    events = []
    pending = None
    ready = False
    for t in sorted(ticks):
        ready = levels.get(t, ready)
        if ready and pending is None:
            pending = t
            events.append(Event(t, 0, "accept", t, limit))
        if not ready and pending is not None:
            raise ValueError(f"work disappeared before service at {t}")
        if t in done:
            if not ready:
                raise ValueError(f"service without work at {t}")
            events.append(Event(t, 0, "reply", pending, outcome="served"))
            pending = None
    return events
