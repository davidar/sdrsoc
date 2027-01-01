# SPDX-License-Identifier: MIT
import unittest
from collections import Counter

from audit import check_call
from bounds import RETURN, decode
from charges import charge, factor, fees
from generate import Insn
from repeat import episode, W
from stride import loops


class Charges(unittest.TestCase):
    def test_loop(self):
        # beq zero,zero,0 followed by c.jr x1. The control abstraction
        # accepts either branch direction, independently of operands.
        image = bytes.fromhex("63000000 8280")
        cost = factor({pc: decode(image, pc) for pc in (0, 4)})
        self.assertEqual(cost, {0: 2, 4: 1})
        toll = fees(image, cost)
        self.assertEqual(toll, {(0, 0): 1})
        cpu = [(i, pc, 0, 0, 0) for i, pc in enumerate([0, 0, 0, 4, 100])]
        visits = Counter()
        self.assertEqual(check_call(image, cost, cpu, range(5), 0, 100, toll, visits), 4)
        self.assertEqual(visits["0x0->0x0"], 2)
        with self.assertRaises(ValueError):
            check_call(image, cost, cpu, range(5), 0, 100)
        with self.assertRaises(ValueError):
            fees(image, {0: 2})

    def test_open_exit_survives_cycle_cut(self):
        for unknown in ({3: ()}, {}):
            graph = {0: ((1,), (3,)), 1: ((0,),), 2: RETURN, **unknown}
            self.assertEqual(factor(graph), {2: 1})
            self.assertEqual(factor(graph, [(0, 3)]), {2: 1})

    def test_callee_and_recursive_continuation(self):
        cost = factor({0: ((1, 0),), 1: RETURN})
        self.assertEqual(charge(cost, 0, (1, 0)), 2)
        self.assertEqual(charge(cost, 0, (0, 0)), 1+cost[0])

    def test_charge_only_the_taken_arm(self):
        graph = {0: ((1,), (2,)), 1: RETURN, 2: ((3,),), 3: ((4,),), 4: ((0,),)}
        cost = factor(graph, [(0, 2)])
        self.assertEqual(charge(cost, 0, (1,)), 0)
        self.assertEqual(charge(cost, 0, (2,)), 4)


class Stride(unittest.TestCase):
    def shape(self, up):
        return {
            0: Insn(0, bytes(4), "bltu" if up else "bgeu", ["x5", "x6", "8"], "loop"),
            8: Insn(8, bytes(4), "lhu", ["x7", "4(x8)"], "loop"),
            12: Insn(12, bytes(2), "add" if up else "sub", ["x5", "x7"], "loop"),
            14: Insn(14, bytes(2), "j", ["0"], "loop")}

    def test_reject_wrong_direction_and_clobber(self):
        code = self.shape(True)
        code[12] = self.shape(False)[12]
        self.assertFalse(list(loops(code)))
        code = self.shape(False)
        code[8].args[0] = "x6"
        self.assertFalse(list(loops(code)))

    def run_steps(self, up, start, limit, steps):
        row, = loops(self.shape(up))
        cpu, mem, state = [], {}, {}
        x = start
        for delta in steps:
            n = len(cpu)
            state[n] = x, limit
            mem[n+1] = False, 100, 2, delta
            x += delta if up else -delta
            cpu += [(n, 0, 0, 0, 0), (n+1, 8, 0, 7, delta),
                    (n+2, 12, 0, 5, x), (n+3, 14, 0, 0, 0)]
        state[len(cpu)] = x, limit
        cpu += [(len(cpu), 0, 0, 0, 0), (len(cpu)+1, 4, 0, 0, 0)]
        return episode(row, cpu, range(len(cpu)), 0, state, mem)[1]

    def test_unsigned_endpoints(self):
        self.assertEqual(self.run_steps(True, 10, 10, [])["cap"], 0)
        self.assertEqual(self.run_steps(False, 10, 10, [2])["cap"], 1)
        self.assertEqual(self.run_steps(True, 10, 19, [2, 3, 4])["cap"], 5)
        self.assertEqual(self.run_steps(False, 19, 10, [5, 5])["cap"], 2)

    def test_missing_step_or_wrap(self):
        for args in [(True, 10, 12, [0]), (True, W-2, W-1, [2]),
                     (False, 5, 3, [4]), (True, 8, 10, [1])]:
            with self.assertRaises(ValueError):
                self.run_steps(*args)
