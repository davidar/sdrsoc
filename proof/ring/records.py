# SPDX-License-Identifier: MIT
"""A directed arc of published length-prefixed records, with one slot reserved."""
from dataclasses import dataclass


@dataclass(frozen=True)
class Record:
    head: int
    header: int
    size: int
    tail: int


class Arc:
    def __init__(self, base, capacity, start, direction, length_mask=0x3fff, first=0x8000):
        if capacity < 3 or direction not in (-1, 1) or not base <= start < base+capacity:
            raise ValueError("invalid ring geometry")
        self.base = base
        self.capacity = capacity
        self.direction = direction
        self.length_mask = length_mask
        self.first = first
        self.start = self.stop = start
        self.records = []
        self.live = set()

    def step(self, ptr, count):
        if not self.base <= ptr < self.base+self.capacity:
            raise ValueError(f"pointer {ptr:#x} outside ring")
        return self.base + (ptr-self.base+self.direction*count) % self.capacity

    def distance(self, src, dst):
        self.step(src, 0)
        self.step(dst, 0)
        return ((dst-src)*self.direction) % self.capacity

    def relocate(self, ptr):
        if self.live:
            raise ValueError("relocation while nonempty")
        self.start = self.stop = self.step(ptr, 0)

    def publish(self, stop, written):
        remaining = self.distance(self.stop, stop)
        if remaining + len(self.live) >= self.capacity:
            raise ValueError("publication overtakes reader")
        ptr, new, live = self.stop, [], set()
        while remaining:
            if remaining < 2:
                raise ValueError("truncated segment header")
            try:
                header = (written[ptr] << 8) | written[self.step(ptr, 1)]
            except KeyError as exc:
                raise ValueError("unwritten segment header") from exc
            if bool(header & self.first) != (not new):
                raise ValueError("incorrect frame boundary")
            size = 2 + (header & self.length_mask)
            if size > remaining:
                raise ValueError("segment crosses published end")
            tail = self.step(ptr, size)
            new.append(Record(ptr, header, size, tail))
            live.update(self.step(ptr, i) for i in range(size))
            remaining -= size
            ptr = tail
        if not live.issubset(written):
            raise ValueError("unwritten bytes in frame")
        self.records.extend(new)
        self.live.update(live)
        self.stop = stop
        return new

    def suffix(self, ptr):
        if ptr == self.stop:
            return []
        for i, record in enumerate(self.records):
            if record.head == ptr:
                return self.records[i:]
        raise ValueError(f"{ptr:#x} is not a published boundary")

    def retire(self, end):
        if not self.records:
            raise ValueError("removing from empty queue")
        count = next((i for i, r in enumerate(self.records) if i and r.header & self.first),
                     len(self.records))
        if end != self.records[count-1].tail:
            raise ValueError("removal does not end at next frame")
        for r in self.records[:count]:
            self.live.difference_update(self.step(r.head, i) for i in range(r.size))
        self.records = self.records[count:]
        self.start = end
        return count


class Scan:
    """Consume a frozen chain. An empty record may still advance the scan."""
    def __init__(self, arc, ptr):
        self.arc, self.pos, self.stop = arc, ptr, arc.stop
        self.pending = arc.suffix(ptr).copy()
        self.read = None
        self.moves = 0

    def header(self, ptr):
        if self.read or ptr != self.pos or not self.pending or self.arc.stop != self.stop:
            raise ValueError("read past stop, repeated read or moved endpoint")
        self.read = self.pending[0]
        return self.read.header

    def advance(self, ptr):
        if not self.read or self.read.tail != ptr or self.arc.stop != self.stop:
            raise ValueError("wrong successor or changed endpoint")
        self.pending.pop(0)
        self.pos, self.read = ptr, None
        self.moves += 1


class Staging:
    """Unpublished bytes of one writer shared by two opposing queues."""
    def __init__(self, arcs):
        self.arcs = arcs
        self.active = self.head = self.tail = self.pending = None
        self.written = {}
        self.check()

    def check(self):
        f, b = self.arcs
        tf = self.tail if self.active == 0 else f.stop
        tb = self.tail if self.active == 1 else b.stop
        points = (f.start, f.stop, tf, tb, b.stop, b.start, f.start)
        if tf == tb or f.start == b.start or sum(
                f.distance(p, q) for p, q in zip(points, points[1:])) != f.capacity:
            raise ValueError("invalid opposing ring layout")

    def start(self, direction):
        if self.active is not None or direction not in (0, 1):
            raise ValueError("invalid writer start")
        self.active = direction
        self.head = self.tail = self.arcs[direction].stop
        self.written.clear()

    def release(self):
        if self.pending is not None:
            raise ValueError("missing append tail update")
        self.active = self.head = self.tail = None
        self.written.clear()
        self.check()

    def store(self, addr, byte, kind):
        if self.active is None or self.pending is not None:
            raise ValueError("unmatched writer access")
        arc = self.arcs[self.active]
        if kind == "append":
            new = arc.step(self.tail, 1)
            if addr != self.tail or new == self.arcs[1-self.active].stop:
                raise ValueError("bad append or no space")
            self.pending = new
        else:
            off = arc.distance(self.head, addr)
            length = arc.distance(self.head, self.tail)
            if kind == "header":
                if length < 2 or off >= 2:
                    raise ValueError("outside reserved header")
            elif kind != "overwrite" or not 2 <= off < length:
                raise ValueError("outside staged payload")
        self.written[addr] = byte

    def advance(self, ptr):
        if self.pending != ptr or ptr is None:
            raise ValueError("tail does not match appended byte")
        self.tail, self.pending = ptr, None
        self.check()

    def rewind(self, ptr):
        arc = self.arcs[self.active]
        if self.pending is not None or arc.distance(self.head, ptr) > arc.distance(self.head, self.tail):
            raise ValueError("rewind outside staged segment")
        while self.tail != ptr:
            self.tail = arc.step(self.tail, -1)
            del self.written[self.tail]
        self.check()

    def publish(self, direction, stop):
        if self.pending is not None or direction != self.active or self.head != stop or self.tail != stop:
            raise ValueError("publishing an incomplete frame")
        new = self.arcs[direction].publish(stop, self.written)
        self.release()
        return new
