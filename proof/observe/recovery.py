# SPDX-License-Identifier: MIT
"""Compare repeated service attempts with a matched, uninterrupted run."""
import argparse
from collections import defaultdict
import json
from pathlib import Path


def classify(attempts, start, stop):
    """Intervals are inclusive. Require a fresh attempt after a completed miss."""
    groups = defaultdict(list)
    for service, begin, end, ok in attempts:
        if end < begin:
            raise ValueError("invalid attempt interval")
        groups[service].append((begin, end, ok))
    results = {}
    for service, rows in groups.items():
        baseline = any(ok and end < start for _, end, ok in rows)
        failures = [end for _, end, ok in rows if not ok and end >= start]
        boundary = max([stop, *failures])
        later = [begin for begin, _, ok in rows if ok and begin > boundary]
        if not baseline:
            verdict = "no_prior_success"
        elif not later:
            verdict = "no_fresh_success_observed"
        elif failures:
            verdict = "resumed"
        else:
            verdict = "still_available"
        results[service] = dict(verdict=verdict, misses=len(failures),
                                fresh_start=min(later, default=None))
    return results


def compare(control, trial, limit):
    from phy import replay
    from service import passed

    original, changed = [json.loads((p / "run.trace.json").read_text()) for p in (control, trial)]
    for field in ("firmware", "simulator", "rtlil", "air", "probes", "options"):
        if original[field] != changed[field]:
            raise ValueError(f"different {field}")
    if original["files"]["input.iq"] != changed["files"]["input.iq"] or original["activity"]:
        raise ValueError("need identical input samples and a clean control")
    expected = {}
    for a in changed["activity"]:
        for i in range(a.get("count", 1)):
            clock = a["at"] + i*a.get("gap", 1)
            if clock in expected:
                raise ValueError("overlapping activity")
            expected[clock] = int(a["word"], 0)

    def commands(path):
        return {tuple(map(int, line.split())) for line in (path / "commands").read_text().splitlines()}

    before, after = commands(control), commands(trial)
    if not expected or not before < after or after - before != set(expected.items()):
        raise ValueError("expected only added activity")
    if not passed(replay(control, limit)):
        raise ValueError("control failed")
    report = replay(trial, limit)
    attempts = []
    spans = {f["seq"]: (f["first"], limit) for f in changed["air"]}
    for p in changed["probes"]:
        if p.get("set") == 113:
            spans[bytes.fromhex(p["value"])[4]] = p["start"], p.get("limit", limit)
    for path in ("receiver", "forward", "ack", "transmit"):
        for f in report[path]["frames"]:
            first, budget = spans[f["seq"]]
            ok = f["issue"] is None and f["outcomes"] == {"ok": 1}
            finish = f["at"] + (f["elapsed"] if ok else budget)
            attempts.append((f'{path} ch{f["channel"]}', first, finish, ok))
    return dict(trial_passed=passed(report), services=classify(attempts, min(expected), max(expected)))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("control", type=Path)
    parser.add_argument("trial", type=Path)
    parser.add_argument("--limit", type=int, default=120000)
    args = parser.parse_args()
    result = compare(args.control, args.trial, args.limit)
    print(json.dumps(result, indent=2))
    raise SystemExit(not result["trial_passed"])
