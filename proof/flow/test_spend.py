# SPDX-License-Identifier: MIT
import unittest

from bounds import solve, alternatives
from counters import accesses, stable, witness
from generate import Insn
from spend import candidates, prove, round_cost


def example():
    # A synthetic 8-bit allowance. Taking the branch needs a nonzero
    # allowance, otherwise the callee returns 1 and leaves the count alone.
    ops = {
        0: "nop", 4: "jal x1,10", 8: "beq x10,x0,0", 12: "jalr x0,0(x1)",
        16: "lbu x7,2(x12)", 20: "beq x7,x0,28", 24: "addi x7,x7,-1",
        28: "sb x7,2(x12)", 32: "addi x10,x0,0", 36: "jalr x0,0(x1)",
        40: "addi x10,x0,1", 44: "jalr x0,0(x1)"}
    return {pc: Insn(pc, bytes(4), op, args[0].split(",") if args else [], "example")
            for pc, text in ops.items() for op, *args in [text.split()]}


def match(code):
    cost = solve({pc: alternatives(i) for pc, i in code.items()})
    site, = candidates(code, cost)
    return site


class Spend(unittest.TestCase):
    def test_success_only(self):
        code = example()
        row, _ = prove(code, match(code))
        self.assertEqual(row["status"], "decreases")
        self.assertEqual(row["bits"], 8)
        self.assertEqual(row["reads"], [16])
        self.assertEqual(row["round_cost"], {"fixed": 9, "calls": {}})

    def test_zero_wrap_or_false_success(self):
        for pc, op, args in [(20, "nop", []), (40, "addi", ["x10", "x0", "0"])]:
            code = example()
            code[pc] = Insn(pc, bytes(4), op, args, "example")
            row, _ = prove(code, match(code))
            self.assertEqual(row["status"], "open")

    def test_unreachable(self):
        code = example()
        code[8] = Insn(8, bytes(4), "bne", ["x0", "x0", "0"], "example")
        self.assertEqual(prove(code, match(code))[0]["status"], "unreachable")

    def test_prefix(self):
        code = example()
        self.assertEqual(round_cost(code, {}, [0, 4], 4, 8), {"fixed": 3, "calls": {"0x10": 1}})
        code[0] = Insn(0, bytes(4), "bne", ["x5", "x6", "0"], "example")
        self.assertIsNone(round_cost(code, {}, [0, 4], 4, 8))
        code[0] = Insn(0, bytes(4), "jal", ["x0", "c"], "example")
        self.assertFalse(list(candidates(code, {16: 6})))

    def test_effective_addresses(self):
        # x10 = 0x1004, x15 = 256, sb x15,-1(x10), lbu x15,-1(x10)
        cpu = [(0, 0, 0, 10, 0x1004), (1, 4, 0, 15, 256),
               (2, 8, 0xfef50fa3, 0, 0), (3, 12, 0xfff54783, 15, 0)]
        self.assertEqual(accesses(cpu), {2: (True, 0x1003, 1, 0), 3: (False, 0x1003, 1, 0)})

    def test_counter_agreement(self):
        site = match(example())
        cpu = [(i, pc) for i, pc in enumerate([16, 0, 16, 28])]
        mem = {0: (False, 100, 1, 2), 2: (False, 100, 1, 2), 3: (True, 100, 1, 1)}
        self.assertEqual(witness(cpu, mem, [0, 2, 3], site), (100, 2, 1))
        for i, bad in [(2, (False, 100, 1, 3)), (3, (True, 101, 1, 1)),
                       (3, (True, 100, 1, 2)), (1, (True, 100, 4, 0))]:
            with self.assertRaises(ValueError):
                witness(cpu, {**mem, i: bad}, [0, 2, 3], site)
        with self.assertRaises(ValueError):
            stable({3: (True, 100, 4, 0)}, 2, 4, 102, 2, set())
