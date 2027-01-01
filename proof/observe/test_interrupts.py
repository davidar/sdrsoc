# SPDX-License-Identifier: MIT
from pathlib import Path
import tempfile
import unittest

from monitor import backlog, check
from interrupts import read_levels


class TestPendingWork(unittest.TestCase):
    def test_silent_after_first(self):
        events = backlog({0: False, 2: True}, [4], 10, 3)
        result = check(events, 10)
        self.assertEqual(result["counts"], {"accepted": 2, "timeout": 1})
        self.assertEqual(events[-1].clock, 5)

    def test_unbroken_and_interrupted(self):
        events = backlog({0: True, 3: False, 8: True, 9: False}, [0, 1, 2, 8], 10, 0)
        self.assertEqual(check(events, 10)["outcomes"], {"served": 4})
        with self.assertRaises(ValueError):
            backlog({0: True, 4: False}, [], 10, 3)
        with self.assertRaises(ValueError):
            backlog({0: False}, [4], 10, 3)

    def test_boundary(self):
        self.assertEqual(check(backlog({0: True}, [], 4, 4), 4)["counts"]["truncated"], 1)
        self.assertEqual(check(backlog({0: True}, [], 5, 4), 5)["counts"]["timeout"], 1)
        self.assertEqual(check(backlog({0: True}, [3], 4, 3), 4)["status"], "ok")

    def test_sparse_levels(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "irq.trace"
            path.write_text("0 0 0\n4 7 0\n6 319 11\n7 31 0\n")
            _, jumps, at = read_levels(path, 12)
            self.assertEqual(jumps, {6: 11})
            self.assertEqual([at(i) for i in [3, 4, 5, 6, 11]], [0, 7, 7, 319, 31])
            for bad in ("1 0 0", "0 0 0\n0 1 0", "0 0 11", "0 256 0"):
                path.write_text(bad)
                with self.assertRaises(ValueError):
                    read_levels(path, 12)
