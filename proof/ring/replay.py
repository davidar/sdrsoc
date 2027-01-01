# SPDX-License-Identifier: MIT
"""Spinel RV32 adapter for records.Arc, using retired stores, loads and calls."""
import argparse
from collections import Counter
import json
from pathlib import Path
import struct
import sys

from records import Arc, Scan, Staging

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/"flow"))
from audit import digest, load_trace
from bounds import linked, alternatives
from counters import accesses

# RV32 object layout. Resolve code positions anew for each ELF.
PREFIX = "_ZN2ot6Spinel6Buffer"
CONST = "_ZNK2ot6Spinel6Buffer"
DIST = CONST+"11GetDistanceEPKhS3_NS1_9DirectionE"
UPDATE = CONST+"16GetUpdatedBufPtrEPhtNS1_9DirectionE"
CLOSE = "17InFrameEndSegmentEt"
INIT, CLEAR = "C1EPht", "5ClearEv"
END, MOVE = "10InFrameEndEv", "28UpdateReadWriteStartPointersEv"
PREP, REMOVE = "22OutFramePrepareSegmentEv", "14OutFrameRemoveEv"
READ, BEGIN = "12ReadUint16AtEPhNS1_9DirectionE", "13OutFrameBeginEv"


START, APPEND = "12InFrameBeginENS1_8PriorityE", "13InFrameAppendEh"
RESET, DISCARD = "12InFrameResetERKNS1_13WritePositionE", "14InFrameDiscardEv"
STORE_KIND = {APPEND: "append", "13WriteUint16AtEPhtNS1_9DirectionE": "header",
              "16InFrameOverwriteERKNS1_13WritePositionEPKht": "overwrite"}
FIELDS = (28, 32, 36, 40, 44, 52, 64, 68, 76)


class Buffer:
    def __init__(self, obj, base, cap):
        if (not obj or not base or not cap or not 3 <= cap <= 0x4001 or
                base < cap or base+2*cap >= 2**32 or obj % 4 or
                (base < obj+84 and obj < base+cap)):
            raise ValueError("bad constructor arguments")
        self.obj, self.base, self.cap = obj, base, cap
        self.arcs = [Arc(base, cap, base, 1), Arc(base, cap, base+cap-1, -1)]
        self.writer, self.fields = Staging(self.arcs), {}
        self.preparing = self.removing = self.relocation = None
        self.events, self.counts = [], Counter()
        self.discard = []

    def access(self, tick, method, write, addr, size, value):
        if addr < self.base+self.cap and self.base < addr+size:
            for p in range(addr, addr+size):
                if not self.base <= p < self.base+self.cap:
                    raise ValueError("partial write or read across ring boundary")
                if write:
                    if any(p in a.live for a in self.arcs):
                        raise ValueError(f"overwrite of published byte {p:#x}")
                    if size != 1 or value is None or self.relocation:
                        raise ValueError("unknown ring byte store")
                    kind = STORE_KIND[method]
                    self.writer.store(p, value, kind)
                    self.counts[kind] += 1
            return
        off = addr-self.obj
        if not 0 <= off < 84:
            return
        if off < 10 and write:
            expected = {0: (4, self.base), 4: (4, self.base+self.cap), 8: (2, self.cap)}
            if method != INIT or expected.get(off) != (size, value):
                raise ValueError("geometry changed")
            self.fields[off] = value
            return
        if not write:
            if self.relocation and off in (32, 36, 64, 68):
                raise ValueError("endpoint read during relocation")
            if off in self.fields and self.fields[off] != value:
                raise ValueError(f"object load disagrees with stores at offset {off}")
            if method == PREP and off == 76:
                if self.preparing is None:
                    self.preparing = Scan(self.arcs[self.fields[52]], value)
                elif self.preparing.pos != value or self.preparing.read is not None:
                    raise ValueError("missed segment advance")
                else:
                    self.counts["prepare_repeats"] += 1
            if method == REMOVE and off in (64, 68):
                arc = self.arcs[(off-64)//4]
                if value != arc.start or self.removing is not None:
                    raise ValueError("wrong removal start")
                self.removing = Scan(arc, value)
            return
        if off not in FIELDS:
            if any(off < x+4 and x < off+size for x in FIELDS):
                raise ValueError("partial pointer write")
            return
        if size != 4 or value is None:
            raise ValueError("unknown pointer write")
        if self.discard:
            if method != DISCARD or (off, value) != self.discard[0]:
                raise ValueError("incorrect discard endpoint")
            self.discard.pop(0)
            self.fields[off] = value
            return
        self.fields[off] = value
        if off in (28, 40, 44):
            w = self.writer
            if method == CLEAR:
                if w.active is not None or self.events or value != (2 if off == 28 else self.base):
                    raise ValueError("unexpected initial writer state")
            elif method == START:
                if off == 28:
                    w.start(value)
                elif value != w.tail:
                    raise ValueError("writer did not start at published end")
            elif method == DISCARD:
                if off != 28 or value != 2 or w.active is None:
                    raise ValueError("incorrect discard")
                stop = self.arcs[w.active].stop
                self.discard = [(44, stop), (40, stop)]
                w.release()
                self.counts["discard"] += 1
            elif method == APPEND and off == 44:
                w.advance(value)
            elif method == RESET and off == 44:
                w.rewind(value)
            elif method == CLOSE and off == 44 and value == w.head:
                w.rewind(value)
            elif method == CLOSE and off == 40 and value == w.tail:
                w.head = value
            elif method != END or off != 28 or value != 2 or w.active is not None:
                raise ValueError("unknown writer field transition")
            return
        if off == 52:
            if value not in (0, 1, 2):
                raise ValueError("invalid direction")
            return
        if method == CLEAR:
            if self.events or self.preparing or self.removing:
                raise ValueError("clear during recording needs a fresh epoch")
            if off != 76 and value != self.arcs[off//4 % 2].start:
                raise ValueError("unexpected initial endpoint")
            return
        if off == 76:
            if method == BEGIN:
                if value != self.arcs[self.fields[52]].start:
                    raise ValueError("wrong frame start")
            elif method == PREP and self.preparing:
                self.preparing.advance(value)
                self.counts["prepare_advances"] += 1
            else:
                raise ValueError("unknown reader update")
            return
        if self.preparing or (self.removing and method != REMOVE):
            raise ValueError("endpoint changed during scan")
        direction = off//4 % 2
        arc = self.arcs[direction]
        if method == MOVE:
            if self.writer.active == direction or value != arc.step(self.arcs[1-direction].start, 1):
                raise ValueError("bad relocation target")
            if off < 64 and self.relocation is None and not arc.live:
                self.relocation = direction, value
            elif off >= 64 and self.relocation == (direction, value):
                arc.relocate(value)
                self.writer.check()
                self.relocation = None
            else:
                raise ValueError("inconsistent empty queue relocation")
        elif method == END and off < 64:
            new = self.writer.publish(direction, value)
            if arc.live & self.arcs[1-direction].live:
                raise ValueError("priority queues overlap")
            self.events.append(dict(tick=tick, op="publish", direction=direction,
                                    stop=value, records=[vars(r) for r in new]))
            self.counts["published"] += len(new)
        elif method == REMOVE and off >= 64:
            scan = self.removing
            if not scan or scan.arc is not arc or scan.pos != value:
                raise ValueError("unmatched removal")
            count = arc.retire(value)
            self.writer.check()
            if count != scan.moves:
                raise ValueError("removal skipped a header")
            self.events.append(dict(tick=tick, op="retire", direction=direction, stop=value, count=count))
            self.counts["retired"] += count
            self.removing = None
        else:
            raise ValueError(f"unexpected endpoint update from {method}")

    def header(self, caller, ptr, direction):
        scan = self.preparing if caller == PREP else self.removing
        if not scan or scan.arc is not self.arcs[direction]:
            raise ValueError("header outside active scan")
        self.counts["header_reads"] += 1
        return scan.header(ptr)


def replay(binary, folder):
    meta, _, _ = load_trace(folder/"run.trace")
    if digest(binary) != meta["firmware"] or digest(folder/"cpu.bin") != meta["files"]["cpu.bin"]:
        raise ValueError("recording mismatch")
    _, code, _ = linked(binary)
    methods = {p: i.symbol[len(PREFIX):] for p, i in code.items() if i.symbol.startswith(PREFIX)}
    def entry(name):
        return min(p for p, method in methods.items() if method == name)
    ctor, read, prepare, close = map(entry, (INIT, READ, PREP, CLOSE))
    distance, update = (min(pc for pc, i in code.items() if i.symbol == name)
                        for name in (DIST, UPDATE))
    callers, removal_returns = {}, set()
    for p, method in methods.items():
        opts = alternatives(code[p])
        if method in (PREP, REMOVE, CLOSE) and opts and len(opts[0]) == 2 and opts[0][0] == read:
            callers[opts[0][1]] = method
        if method == REMOVE and opts and len(opts[0]) == 2 and opts[0][0] == update:
            removal_returns.add(opts[0][1])
    if set(callers.values()) != {PREP, REMOVE, CLOSE} or len(removal_returns) != 1:
        raise ValueError("missing direct header calls")
    cpu = list(struct.iter_unpack("<5I", (folder/"cpu.bin").read_bytes()))
    mem = accesses(cpu)
    regs = [None]*32
    objects = {}
    pending = prep = geometry = None
    for i, (tick, pc, _, rd, value) in enumerate(cpu):
        method = methods.get(pc)
        try:
            if pc == ctor:
                if regs[10] in objects:
                    raise ValueError("duplicate construction")
                objects[regs[10]] = Buffer(*regs[10:13])
            if geometry and pc == geometry[0]:
                ret, expected, obj = geometry
                if regs[10] != expected:
                    raise ValueError("incorrect circular address or distance")
                if ret in removal_returns:
                    obj.removing.advance(expected)
                geometry = None
            if pc in (distance, update):
                if geometry:
                    raise ValueError("nested geometry call")
                obj = objects[regs[10]]
                arc = obj.arcs[regs[13]]
                ptr, arg = regs[11:13]
                if pc == distance:
                    expected = arc.distance(ptr, arg)
                    obj.counts["distances"] += 1
                else:
                    if arg > arc.capacity:
                        raise ValueError("more than one revolution")
                    expected = arc.step(ptr, arg)
                    obj.counts["moves"] += 1
                    if expected != ptr+arc.direction*arg:
                        obj.counts["wraps"] += 1
                geometry = regs[1], expected, obj
            if pc == close and regs[11] != 0:
                raise ValueError("unmodelled header flags")
            if pc == prepare:
                if prep:
                    raise ValueError("reentrant scan")
                prep = regs[1], objects[regs[10]]
            if prep and pc == prep[0]:
                if not prep[1].preparing:
                    raise ValueError("no observed scan start")
                prep[1].preparing = None
                prep = None
            if pc == read and regs[1] in callers:
                if pending:
                    raise ValueError("reentrant header read")
                obj = objects[regs[10]]
                if callers[regs[1]] == CLOSE:
                    ptr = regs[11]
                    arc = obj.arcs[regs[12]]
                    header = (obj.writer.written[ptr] << 8) | obj.writer.written[arc.step(ptr, 1)]
                    if header & arc.length_mask:
                        raise ValueError("stale length bits before segment close")
                    obj.counts["writer_headers"] += 1
                else:
                    header = obj.header(callers[regs[1]], regs[11], regs[12])
                pending = regs[1], header
            if pending and pc == pending[0]:
                if regs[10] != pending[1]:
                    raise ValueError("reader decoded a different header")
                pending = None
            if i in mem:
                for obj in objects.values():
                    obj.access(tick, method, *mem[i])
        except (ValueError, KeyError, IndexError, TypeError) as exc:
            raise ValueError(f"clock {tick} PC {pc:#x} {method}: {exc}") from exc
        regs[rd] = value
    if pending or prep or geometry or any(
            b.discard or b.removing or b.relocation or b.writer.active is not None for b in objects.values()):
        raise ValueError("recording ends during operation")
    if not objects or not any(b.counts["header_reads"] and b.counts["retired"] for b in objects.values()):
        raise ValueError("no writer to reader coverage")
    return dict(sha256=meta["firmware"], buffers=[dict(address=b.obj, base=b.base, capacity=b.cap,
                counts=b.counts, events=b.events, unread=[len(a.records) for a in b.arcs])
                for b in objects.values()])


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    for name in ("binary", "folder", "output"):
        p.add_argument(name, type=Path)
    args = p.parse_args()
    data = replay(args.binary, args.folder)
    args.output.write_text(json.dumps(data, indent=2)+"\n")
    for b in data["buffers"]:
        print(hex(b["base"]), b["capacity"], b["counts"], b["unread"])
