# SPDX-License-Identifier: MIT
"""Combine the pointer routine's checked cost with event counts on the reader graph."""
import argparse
import hashlib
import json
from pathlib import Path

from codec import PREFIX, PREP, UPDATE, analyse, alternatives, expressions, query, solve
from geometry import query as geometry
from charges import summarize
from stride import loops

READER = PREFIX+"16OutFrameReadByteEv"


def combine(binary):
    image, code, _, _ = analyse(binary)
    entries = {}
    for pc, i in code.items():
        entries[i.symbol] = min(pc, entries.get(i.symbol, pc))
    read, move, scan = [entries[k] for k in (READER, UPDATE, PREFIX+PREP)]
    smt, info = geometry(code, UPDATE)
    if not solve(smt) or not solve(query(expressions(code))):
        raise ValueError("geometry or length expression not verified")
    graph = {pc: alternatives(i) for pc, i in code.items()}
    body = {pc for pc, i in code.items() if i.symbol == UPDATE}
    # Replacing an implementation with a summary is valid at its entry only.
    if any(child in body and child != move for pc in graph if pc not in body
           for path in graph[pc] for child in path):
        raise ValueError("unexpected jump into summarized routine")
    rows = list(loops(code))
    cuts = [(r["header"], r["load"]) for r in rows]
    counts = {}
    for name, target in [("scans", scan), ("pointer_calls", move)]:
        weights = {pc: int(pc == target) for pc in graph}
        counts[name] = summarize(graph, read, weights, [move], cuts)
    weights = dict.fromkeys(graph, 1)
    weights[move] = info["max_instructions"]
    counts["instructions"] = summarize(graph, read, weights, [move], cuts)
    summary = counts["instructions"]
    if counts["scans"] != dict(base=1, terms=[]) or len(summary["terms"]) != 1:
        raise ValueError("additional loop or scan needs a separate bound")
    term, = summary["terms"]
    latch = term["pc"]
    if code[latch].symbol != PREFIX+PREP or len(graph[latch]) != 2 or term["front"] != list(graph[latch][1]):
        raise ValueError("remaining charge is not a scan branch")
    # Identify the retry header independently as the load of the segment tail.
    dest, = term["front"]
    if code[dest].symbol != PREFIX+PREP or code[dest].op != "lw" or code[dest].args[1] != "76(x8)":
        raise ValueError("unrecognized scan entry")
    return dict(sha256=hashlib.sha256(image).hexdigest(), move=info, **counts)


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("binary", type=Path)
    p.add_argument("output", type=Path)
    args = p.parse_args()
    report = combine(args.binary)
    args.output.write_text(json.dumps(report, indent=2)+"\n")
    print(report)
