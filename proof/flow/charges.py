# SPDX-License-Identifier: MIT
"""Factor instruction bounds into a base cost plus costs of repeating particular edges."""
import argparse
from collections import defaultdict, deque
import hashlib
import json
from pathlib import Path

from bounds import analyse, alternatives, decode, obligations, solve
from stride import loops


def charge(cost, pc, option, weight=1):
    return max(0, weight + sum(cost[x] for x in option) - cost[pc])


def factor(graph, cuts=(), weights=None):
    """Break cycles for cost discovery only. Check costs against *all* original edges."""
    remove = set(cuts)

    def reduced():
        return {pc: tuple(tuple(x for x in option if (pc, x) not in remove)
                          for option in choices) for pc, choices in graph.items()}

    for pc, holes in obligations(reduced()).items():
        remove.update((pc, x) for kind, x in holes if kind == "cycle")
    costs = solve(reduced(), weights)
    # Removing a cycle dependency must never hide an unsupported exit.
    parents = defaultdict(set)
    todo = deque()
    for pc, options in graph.items():
        for option in options:
            for child in option:
                parents[child].add(pc)
                if child not in costs:
                    todo.append(pc)
    while todo:
        pc = todo.popleft()
        if pc in costs:
            del costs[pc]
            todo.extend(parents[pc])
    return costs


def summarize(graph, root, weights, leaves=(), cuts=()):
    """Bound a nonnegative event count per invocation, with optional callee summaries."""
    seen, pending = {}, [root]
    while pending:
        pc = pending.pop()
        if pc in seen:
            continue
        if type(weights[pc]) is not int or weights[pc] < 0:
            raise ValueError("need a nonnegative charge")
        seen[pc] = ((),) if pc in leaves else graph[pc]
        for option in seen[pc]:
            pending.extend(option)
    cost = factor(seen, cuts, weights)
    if root not in cost:
        raise ValueError("unresolved transfer in summary")
    terms = []
    for pc, options in seen.items():
        for option in options:
            extra = charge(cost, pc, option, weights[pc])
            if extra:
                terms.append(dict(pc=pc, front=list(option), extra=extra))
    return dict(base=cost[root], terms=terms)


def fees(image, cost):
    charges = {}
    for pc, value in cost.items():
        options = decode(image, pc)
        if not options or type(value) is not int or value < 1:
            raise ValueError(f"invalid site at {pc:#x}")
        for option in options:
            if any(x not in cost for x in option):
                raise ValueError(f"open successor at {pc:#x}")
            extra = charge(cost, pc, option)
            if extra:
                charges[pc, option[0]] = extra
    return charges


def report(binary):
    image, code, entries, old = analyse(binary)
    sites = list(loops(code))
    graph = {pc: alternatives(i) for pc, i in code.items()}
    cost = factor(graph, [(r["header"], r["load"]) for r in sites])
    charges = fees(image, cost)
    print(len(entries.keys() & cost.keys()), "entries with conditional costs,",
          len((entries.keys() & cost.keys()) - old.keys()), "new,", len(charges), "charged edges")
    return dict(sha256=hashlib.sha256(image).hexdigest(), instructions=len(code), loops=sites,
                entries={hex(pc): dict(name=name, base=cost.get(pc), bound=old.get(pc))
                         for pc, name in entries.items()},
                charges=[dict(pc=pc, target=x, extra=n) for (pc, x), n in sorted(charges.items())],
                cost={hex(pc): value for pc, value in cost.items()})


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("binary", type=Path)
    p.add_argument("output", type=Path)
    args = p.parse_args()
    args.output.write_text(json.dumps(report(args.binary), indent=2)+"\n")
