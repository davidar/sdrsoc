# SPDX-License-Identifier: MIT
import unittest

import layout
import writer
from effects import contract, paths
from generate import Insn
from records import Arc, Staging
from replay import Buffer, DISCARD
from spend import bv, narrow


def append(w, byte):
    w.store(w.tail, byte, "append")
    w.advance(w.arcs[w.active].step(w.tail, 1))


class Writer(unittest.TestCase):
    def test_fill_discard_reuse(self):
        for d in (0, 1):
            w = Staging([Arc(100, 8, 100, 1), Arc(100, 8, 107, -1)])
            w.start(d)
            for i in range(6):
                append(w, i)
            with self.assertRaisesRegex(ValueError, "no space"):
                append(w, 7)
            w.release()
            w.start(1-d)
            for byte in (128, 1, 77, 99):
                append(w, byte)
            arc = w.arcs[1-d]
            with self.assertRaisesRegex(ValueError, "payload"):
                w.store(w.head, 0, "overwrite")
            w.rewind(arc.step(w.head, 3))
            self.assertNotIn(w.tail, w.written)
            w.store(arc.step(w.head, 2), 88, "overwrite")
            w.head = w.tail
            w.publish(1-d, w.tail)
            self.assertEqual(len(arc.live), 3)

    def test_wrong_discard_endpoint(self):
        b = Buffer(200, 100, 8)
        b.writer.start(1)
        b.access(1, DISCARD, True, 228, 4, 2)
        with self.assertRaisesRegex(ValueError, "discard endpoint"):
            b.access(2, DISCARD, True, 244, 4, 100)

    def test_missing_space_guard(self):
        cases = list(layout.obligations())
        self.assertEqual(layout.verify(cases, layout.script(cases)), [])
        bad = [(name, f"(= w{other} t{other})", goal)
               for name, _, goal in cases if name.startswith("append_")
               for other in ["b" if name == "append_f" else "f"]]
        self.assertEqual(layout.verify(bad, layout.script(bad)), ["append_f", "append_b"])

    def test_conditional_store(self):
        def check(branch="beq", offset=1, rd="x10"):
            ops = [("lbu", ["x5", "0(x10)"]), (branch, ["x5", "x0", "10"]),
                   ("sb", ["x11", f"{offset}(x10)"]), ("addi", [rd, "x0", "0"]),
                   ("jalr", ["x0", "0(x1)"])]
            code = {4*i: Insn(4*i, bytes(4), op, args, "test") for i, (op, args) in enumerate(ops)}
            cond = f"(= {narrow('read0', 8)} {bv(0)})"
            load = ("lbu", "in10")
            store = ("sb", f"(bvadd in10 {bv(1)})", narrow("in11", 8))
            spec = [(cond, [load, ("return", None)]),
                    (f"(not {cond})", [load, store, ("return", bv(0))])]
            return writer.solve(contract(paths(code, 0, {}), [], spec), len(spec))

        self.assertTrue(check())
        self.assertFalse(check("bne"))
        self.assertFalse(check(offset=2))
        with self.assertRaisesRegex(ValueError, "lost saved register"):
            check(rd="x8")
