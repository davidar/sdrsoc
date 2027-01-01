# SPDX-License-Identifier: MIT
"""Record the existing joint bench or check its saved samples without an HDL toolchain."""
import argparse
import hashlib
import json
from collections import deque, namedtuple
from pathlib import Path

from monitor import Event, check

Sample = namedtuple("Sample", "clock reset run req dbg we addr ack err rdata host put data "
                    "level pop head take cpu passed ready out "
                    "host_cmd accept read hci spinel valid word", defaults=[None] * 7)


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def read(path, schema=1):
    rows = []
    with path.open() as stream:
        for line in stream:
            if line.startswith("end "):
                end = int(line.split()[1])
                if stream.read() or not rows or rows[0].clock != 0 or rows[-1].clock >= end:
                    raise ValueError("bad trace boundary")
                return rows, end
            values = line.split()
            if len(values) != {1: 21, 2: 28}[schema]:
                raise ValueError("sample width disagrees with schema")
            row = Sample(*map(int, values))
            if rows and rows[-1].clock >= row.clock:
                raise ValueError("unordered samples")
            rows.append(row)
    raise ValueError("missing end marker")


def decode(rows, quiet, end):
    commands, reads = [], []
    queue = deque()
    request = None
    cpu_epoch = ram_epoch = peak = 0
    running = resetting = False
    prev = -1
    for s in rows:
        t = s.clock
        if queue and t != prev + 1:
            raise ValueError(f"missing FIFO observation after {prev}")
        prev = t
        if s.reset and not resetting:
            ram_epoch += 1
            reads.append(Event(t, ram_epoch, "reset"))
            request = None
        resetting = bool(s.reset)
        if running and (s.reset or not s.run):
            cpu_epoch += 1
            commands.append(Event(t, cpu_epoch, "reset"))
            queue.clear()
        running = s.run and not s.reset
        if resetting:
            continue
        # The bench holds the core, issues one read at a time and waits for
        # its answer. A second pulse would make an untagged reply ambiguous.
        if s.req:
            if running or s.we or s.dbg or request is not None:
                raise ValueError(f"outside single held-core RAM read protocol at {t}")
            request = t
            reads.append(Event(t, ram_epoch, "accept", t, 2))
        if s.ack or s.err:
            if request is None or s.ack == s.err:
                raise ValueError(f"ambiguous RAM response at {t}")
            reads.append(Event(t, ram_epoch, "reply", request, outcome="error" if s.err else "ack"))
            request = None
        if not running:
            continue
        if s.host and t >= quiet:
            raise ValueError(f"host silence assumption broken at {t}")
        if s.level != len(queue) or s.ready != bool(queue) or not s.pop == s.take == s.cpu:
            raise ValueError(f"inconsistent FIFO/merge signals at {t}")
        if queue and s.head != queue[0][1]:
            raise ValueError(f"unexpected FIFO head at {t}")
        # SyncFIFO reads the old head even on a simultaneous enqueue.
        if s.pop:
            if not queue:
                raise ValueError(f"empty dequeue at {t}")
            key, _ = queue.popleft()
            commands.append(Event(t, cpu_epoch, "reply", key, outcome="passed" if s.passed else "refused"))
        if s.put:
            queue.append((t, s.data))
            peak = max(peak, len(queue))
            # A quiet service interval starts no earlier than the next edge.
            # Any earlier takes can only reduce the selected word's position.
            limit = max(0, quiet - (t + 1)) + 68 * len(queue)
            commands.append(Event(t, cpu_epoch, "accept", t, limit))
    if queue and prev + 1 != end:
        raise ValueError("missing trailing FIFO observation")
    return commands, reads, peak


def capture(path, core, clocks, burst, schedule=None):
    from sdrsoc.sim.joint.bench import Bench, P, core_path, word
    from sdrsoc.sim.tools import firmware

    fw = firmware("SDRSOC_OTRCP_FW")
    b = Bench(core, trace=path)
    try:
        b.push(11, "state", 1)
        b.load(fw)
        quiet = b.cyc
        probes = []
        if burst:
            start, length = burst
            if start < 2 or length < 1 or start + length >= clocks:
                raise ValueError("burst must fit inside the run")
            quiet = b.host([word(P.op_control, 0x80)] * length, b.cyc + start, gap=1) + 1
        if schedule:
            probes = schedule(b, P)
            quiet = max(quiet, max(p["last"] for p in probes) + 1)
        b.run(b.cyc + clocks)
    finally:
        b.close()
    if b.p.returncode:
        raise RuntimeError("simulator failed")
    metadata = dict(schema=2, clock="sync pre-edge", firmware=digest(fw), core=core,
                    core_sha256=digest(core_path(core)), simulator=digest(Path(b.p.args[0])),
                    options=dict(otrcp=True, eb=True, aes="aesccm", trng="model",
                                 slow=0, bank257=False, wdt_feed=False),
                    sources=dict(ram="Soc.xb", fifo="Soc.cmdf", merge="CmdMerge",
                                 gate="Soc.cmd_out_stb", radio="bench state=1, idle"),
                    burst=burst, quiet=quiet, probes=probes, trace=digest(path))
    Path(str(path) + ".json").write_text(json.dumps(metadata, indent=2) + "\n")


def load_trace(path):
    meta = json.loads(Path(str(path) + ".json").read_text())
    if meta["schema"] not in (1, 2) or meta["trace"] != digest(path):
        raise ValueError("wrong trace or schema")
    rows, end = read(path, meta["schema"])
    return meta, rows, end


def replay(path):
    meta, rows, end = load_trace(path)
    commands, reads, peak = decode(rows, meta["quiet"], end)
    return dict(commands=check(commands, end), reads=check(reads, end), peak=peak)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("path", type=Path)
    parser.add_argument("--record", action="store_true")
    parser.add_argument("--core", default="min_strict")
    parser.add_argument("--clocks", type=int, default=400000)
    parser.add_argument("--burst", nargs=2, type=int, metavar=("START", "LENGTH"))
    args = parser.parse_args()
    if args.record:
        capture(args.path, args.core, args.clocks, args.burst)
    report = replay(args.path)
    print(json.dumps(report, indent=2))
    raise SystemExit(any(report[k]["status"] != "ok" for k in ("commands", "reads"))
                     or "error" in report["reads"]["outcomes"]
                     or "refused" in report["commands"]["outcomes"])
