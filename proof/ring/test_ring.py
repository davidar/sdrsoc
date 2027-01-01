# SPDX-License-Identifier: MIT
import unittest

from records import Arc, Scan
from replay import Buffer, END, MOVE, APPEND, START, CLOSE
from codec import query, solve, bv
from geometry import modular
from charges import summarize
from generate import Insn
from values import values, leaf_paths


def frame(arc, payloads):
    data = {}
    p = arc.stop
    for n, payload in enumerate(payloads):
        header = (0 if n else 0x8000) | len(payload)
        for b in header.to_bytes(2, "big")+payload:
            data[p] = b
            p = arc.step(p, 1)
    return p, data


class Publication(unittest.TestCase):
    def test_both_directions_and_split_headers(self):
        for direction in (-1, 1):
            for cap in range(7, 21):
                for start in range(cap):
                    a = Arc(100, cap, start+100, direction)
                    end, writes = frame(a, [b"", b"xy"])
                    a.publish(end, writes)
                    s = Scan(a, a.start)
                    for width in (2, 4):
                        self.assertEqual((s.header(s.pos) & 0x3fff)+2, width)
                        s.advance(a.step(s.pos, width))
                    self.assertEqual(s.pos, end)
                    self.assertEqual(a.retire(end), 2)
                    self.assertFalse(a.live)

    def test_only_empty_records(self):
        a = Arc(0, 2048, 0, -1)
        a.publish(*frame(a, [b""]*1023))
        scan = Scan(a, 0)
        for _ in range(1023):
            self.assertEqual(scan.header(scan.pos) & 0x3fff, 0)
            scan.advance(a.step(scan.pos, 2))
        self.assertEqual(scan.pos, a.stop)
        with self.assertRaises(ValueError):
            scan.header(scan.pos)
        self.assertEqual(a.retire(scan.pos), 1023)

    def test_remove_then_reuse(self):
        a = Arc(0, 10, 8, 1)
        first, writes = frame(a, [b"abc"])
        a.publish(first, writes)
        second, writes = frame(a, [b"yz"])
        a.publish(second, writes)
        with self.assertRaises(ValueError):
            a.retire(second)
        with self.assertRaises(ValueError):
            a.publish(*frame(a, [b""]))
        a.retire(first)
        a.publish(*frame(a, [b"xyz"]))
        self.assertEqual([r.size for r in a.records], [4, 5])
        self.assertEqual(a.distance(a.start, a.stop), 9)

    def test_corrupt_header_or_missing_data(self):
        for data in ([0, 1, 0], [128, 2, 0], [128, 1], [128, 0, 128, 0]):
            a = Arc(0, 12, 0, 1)
            with self.assertRaises(ValueError):
                a.publish(max(len(data), 3), dict(enumerate(data)))
            self.assertFalse(a.live)

    def test_wrong_step_and_moving_endpoint(self):
        a = Arc(0, 12, 0, 1)
        a.publish(*frame(a, [b""]))
        s = Scan(a, 0)
        s.header(0)
        with self.assertRaises(ValueError):
            s.advance(0)
        a.publish(*frame(a, [b""]))
        with self.assertRaises(ValueError):
            s.advance(2)

    def test_committed_overwrite_and_relocation(self):
        b = Buffer(64, 256, 32)
        b.access(0, START, True, 92, 4, 0)
        for offset, value in enumerate([128, 0]):
            b.access(1, APPEND, True, 256+offset, 1, value)
            b.access(1, APPEND, True, 108, 4, 257+offset)
        b.access(1, CLOSE, True, 104, 4, 258)
        b.access(2, END, True, 96, 4, 258)
        with self.assertRaises(ValueError):
            b.access(3, "writer", True, 256, 1, 0)
        with self.assertRaises(ValueError):
            b.access(4, MOVE, True, 96, 4, 262)


class Expressions(unittest.TestCase):
    def test_writer_reader_disagreement(self):
        step = f"(bvadd (bvand header {bv(16383)}) {bv(2)})"
        encode = f"(bvor (bvand (bvor header flags) {bv(49152)}) (bvsub distance {bv(2)}))"
        expr = dict(flags={0: bv(0)}, encode={1: encode}, prepare={2: step, 3: bv(2)}, remove={4: step})
        self.assertTrue(solve(query(expr)))
        expr["remove"][4] = step.replace(bv(2), bv(1))
        self.assertFalse(solve(query(expr)))

    def test_modular_lowering(self):
        script = modular("""(set-logic QF_BV)
(declare-const a (_ BitVec 32))
(assert (= a #xffffffff))
(check-sat)
(assert (distinct (bvadd a #x00000001) #x00000000))
(check-sat)""")
        self.assertTrue(solve(script))

    def test_over_limit_is_an_obligation(self):
        code = {0: Insn(0, bytes(2), "j", ["0"], "loop")}
        self.assertEqual(list(leaf_paths(code, 0, {}, {})), [((), None, (0, 0, 0))])

    def test_two_reads_forget_old_result(self):
        code = {0: Insn(0, bytes(4), "jal", ["x1", "10"], "foo"),
                4: Insn(4, bytes(2), "mv", ["x8", "x10"], "foo"),
                6: Insn(6, bytes(4), "jal", ["x1", "10"], "foo"),
                10: Insn(10, bytes(2), "jr", ["x1"], "foo")}
        state = values(code, 0, {}, {16: "header"})[10]
        self.assertNotIn("x8", state)
        self.assertEqual(state["x10"], "header")

    def test_nested_event_counts(self):
        graph = {0: ((4, 1),), 1: ((2,), (0,)), 2: ((),), 4: ()}
        weights = {pc: int(pc == 4) for pc in graph}
        self.assertEqual(summarize(graph, 0, weights, [4]),
                         dict(base=1, terms=[dict(pc=1, front=[0], extra=1)]))
        with self.assertRaises(ValueError):
            summarize(graph, 0, weights)
