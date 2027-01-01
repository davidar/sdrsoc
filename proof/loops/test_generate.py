# SPDX-License-Identifier: MIT
import unittest

from generate import disassemble, loops
from verify_bytes import verify


class TestExtraction(unittest.TestCase):
    def test_linked_addresses(self):
        asm = """00000002 <wait>:
 2: 4398 c.lw x14,0(x15)
 4: df7d c.beqz x14,2 <wait>
"""
        binary = bytes.fromhex("0000 9843 7ddf")
        body, = loops(disassemble(asm, binary))
        self.assertEqual([i.pc for i in body], [2, 4])
        self.assertEqual(body[0].symbol, "wait")
        with self.assertRaises(ValueError):
            list(disassemble(asm, binary[:-1]))

    def test_noncontiguous(self):
        asm = """00000000 <wait>:
 0: 4398 c.lw x14,0(x15)
 4: df75 c.beqz x14,0 <wait>
"""
        self.assertEqual(list(loops(disassemble(asm, bytes.fromhex("9843 0100 75df")))), [])

    def test_generated_map(self):
        src = "\ncode i = cond (eqb i 1) 513 (cond (eqb i 2) 1027 (0))"
        image = bytes.fromhex("0000 0102 0304")
        verify(src, image, 2, 6)
        for wrong in [src.replace("513", "512"), src.replace("i 1", "i 0"), src + "0"]:
            with self.assertRaises(ValueError):
                verify(wrong, image, 2, 6)


class TestCalls(unittest.TestCase):
    def test_jump_and_link(self):
        from calls import discover
        from generate import Insn
        code = [
            Insn(0x10, b"1234", "jal", ["x1", "40"], "a"),
            Insn(0x20, b"1234", "jal", ["x0", "40"], "b"),
            Insn(0x30, b"1234", "jal", ["x1", "80"], "c"),
            Insn(0x50, b"12", "jr", ["x1"], "wait"),
        ]
        sites, tail = discover(code, 0x40, 0x50, {"tail": ["jr"]})
        self.assertEqual(sites, code[:2])
        self.assertEqual(tail, code[-1:])
        with self.assertRaises(ValueError):
            discover(code, 0x40, 0x50, {"tail": ["sw", "jr"]})
        with self.assertRaises(ValueError):
            discover(code, 0x44, 0x50, {"tail": ["jr"]})

    def test_separate_byte_maps(self):
        source = "\ntail i = cond (eqb i 0) 1 (0)\njal2 i = cond (eqb i 1) 2 (0)"
        image = bytes.fromhex("0100 0200")
        verify(source, image, 0, 2, "tail")
        verify(source, image, 2, 4, "jal2")
        with self.assertRaises(ValueError):
            verify(source, image, 2, 4, "tail")

    def test_operandless_instruction(self):
        ins, = disassemble(" 0: 10500073 wfi\n", bytes.fromhex("73005010"))
        self.assertEqual((ins.pc, ins.op, ins.args), (0, "wfi", []))
