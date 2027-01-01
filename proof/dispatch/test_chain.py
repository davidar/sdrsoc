# SPDX-License-Identifier: MIT
import unittest
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "loops"))
from chain import prefix
from generate import Insn, steps


class TestPrefix(unittest.TestCase):
    def test_must_follow_first_call(self):
        first = Insn(0, bytes(2), "jal", ["x1", "10"], "a")
        later = Insn(2, bytes(2), "jal", ["x1", "20"], "a")
        self.assertEqual(prefix([first, later], "a", 16), [first])
        with self.assertRaises(ValueError):
            prefix([first, later], "a", 32)

    def test_missing_bytes(self):
        first = Insn(0, bytes(2), "addi", [], "a")
        call = Insn(4, bytes(2), "jal", ["x1", "10"], "a")
        with self.assertRaises(ValueError):
            prefix([first, call], "a", 16)

    def test_checkpoint_requires_proof(self):
        lines = []
        block = [Insn(i, bytes(2), "addi", [], "a") for i in (0, 2)]
        _, facts, _ = steps(lines, block, "0", ["pc", "x"], "init", {1: {0: 0}})
        self.assertEqual(facts, "p1, at1x0, d1")
        self.assertIn("let at1x0 : (s (suc 0)).x 0 ≡ 0 = grind only (pc, x, d0, p1)", "\n".join(lines))
