# SPDX-License-Identifier: MIT
import hashlib
import unittest

from audit import account_spans, annotate, check_call, contexts, validate_calls
from bounds import RETURN, decode, obligations, solve, verify
from emit import emit
from generate import Insn


def samples(pcs):
    return [(10*i, pc, 0, 0, 0) for i, pc in enumerate(pcs)]


# jal x1,+6; c.jr x1; c.nop; c.jr x1
IMAGE = bytes.fromhex("ef006000 8280 0100 8280")
COST = {0: 4, 4: 1, 6: 2, 8: 1}


class Bounds(unittest.TestCase):
    def test_queue_wait_accounting(self):
        windows = account_spans(samples([0, 4, 4, 8]), [0, 1, 0, 0], [0, 4, 8],
                                {0: "a", 4: "b", 8: "c"}, COST,
                                [(0, 30, True), (30, 37, False)], 37)
        self.assertEqual([w["clocks"] for w in windows], [30, 7])
        self.assertEqual(windows[0]["interrupt_context"], 10)
        self.assertEqual(windows[0]["routines"][0]["clocks"], 20)
        self.assertFalse(windows[1]["complete"])


    def test_call_and_continuation(self):
        graph = {pc: decode(IMAGE, pc) for pc in COST}
        self.assertEqual(graph[0], ((6, 4),))
        self.assertEqual(solve(graph), COST)
        verify(IMAGE, COST)
        for bad in [{**COST, 0: 3}, {**COST, 4: 0}, {**COST, 8: True},
                    {pc: n for pc, n in COST.items() if pc != 6}]:
            with self.assertRaises(ValueError):
                verify(IMAGE, bad)

    def test_branch_and_backward_jump(self):
        # beq x0,x0,+8. The checker considers both directions.
        self.assertEqual(decode(bytes.fromhex("63040000"), 0), ((4,), (8,)))
        graph = {0: ((4,), (8,)), 4: RETURN, 8: ((4,),)}
        self.assertEqual(solve(graph), {0: 3, 4: 1, 8: 2})
        self.assertEqual(obligations(graph), {})
        graph[8] = ((0,),)
        self.assertEqual(solve(graph), {4: 1})
        self.assertEqual(obligations(graph), {8: [("cycle", 0)]})

    def test_recursion_and_unknowns(self):
        graph = {0: ((2, 4),), 2: ((0, 4),), 4: RETURN, 6: (), 8: ((10,),)}
        self.assertEqual(solve(graph), {4: 1})
        self.assertEqual(obligations(graph), {2: [("cycle", 0)], 6: [("unsupported", None)],
                                               8: [("missing", 10)]})
        for text in ("0290", "8287", "67800500", "73005010", "ef00"):
            self.assertEqual(decode(bytes.fromhex(text), 0), ())
        self.assertEqual(decode(bytes.fromhex("67800000"), 0), RETURN)

    def test_emit_closure(self):
        report = dict(sha256=hashlib.sha256(IMAGE).hexdigest(),
                      entries={"0x0": {"name": "root"}}, cost={hex(k): v for k, v in COST.items()})
        src = emit(IMAGE, report, ["root"])
        self.assertIn("pcs = 0 ∷ 4 ∷ 6 ∷ 8 ∷ []", src)
        with self.assertRaises(ValueError):
            emit(IMAGE+b"x", report, ["root"])
        with self.assertRaises(ValueError):
            emit(IMAGE, report, ["other"])

    def test_return_checks(self):
        cpu = samples([0, 6, 8, 4, 100])
        self.assertEqual(check_call(IMAGE, COST, cpu, range(5), 0, 100), 4)
        self.assertIsNone(check_call(IMAGE, COST, cpu, range(4), 0, 100))
        for index in (1, 3, 4):
            broken = cpu.copy()
            broken[index] = (10*index, 200, 0, 0, 0)
            with self.assertRaises(ValueError):
                check_call(IMAGE, COST, broken, range(5), 0, 100)

    def test_interrupt_gap(self):
        cpu = samples([90, 0, 6, 30, 32, 8, 4, 100])
        cpu[0] = (0, 90, 0, 1, 100)
        cpu[4] = (40, 32, 0x30200073, 0, 0)
        streams, owners = contexts(cpu, [25])
        self.assertEqual(owners, [0, 0, 0, 25, 25, 0, 0, 0])
        calls = validate_calls(IMAGE, {0: "test"}, COST, cpu, streams)
        self.assertEqual(calls["0x0"]["observed"], 4)
        with self.assertRaises(ValueError):
            contexts(cpu, [])

    def test_cycle_hits_ignore_preemption(self):
        code = {0: Insn(0, b"xx", "j", ["0"], "spin")}
        windows = [dict(start=0, end=30)]
        annotate(windows, code, samples([0, 100, 0, 0, 0]), {0: [0, 2, 3, 4], 9: [1]})
        self.assertEqual(windows[0]["open_edges"][0]["count"], 2)


if __name__ == "__main__":
    unittest.main()
