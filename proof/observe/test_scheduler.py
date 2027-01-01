# SPDX-License-Identifier: MIT
import unittest

from scheduler import Queue
from monitor import check


class TestQueue(unittest.TestCase):
    def test_duplicates_and_requeue(self):
        q = Queue(10)
        q.change(1, 8, 0)
        q.change(2, 16, 0)
        q.change(3, 8, 1)
        q.pop(4, 8)
        q.change(5, 8, 0)
        q.start(6, 8)
        q.finish(7)
        q.pop(8, 16)
        q.start(9, 16)
        q.finish(10)
        q.pop(11, 8)
        q.start(12, 8)
        q.finish(13)
        self.assertEqual(q.counts["duplicates"], 1)
        self.assertEqual(check(q.wait, 14)["outcomes"], {"selected": 3})
        self.assertEqual(check(q.returns, 14)["outcomes"], {"returned": 3})

    def test_cancel(self):
        q = Queue(5)
        q.change(1, 8, 0)
        q.change(2, 16, 0)
        q.change(3, 8, 1, remove=True)
        q.pop(4, 16)
        q.start(5, 16)
        self.assertEqual(check(q.wait, 6)["outcomes"], {"selected": 1, "cancelled": 1})

    def test_incomplete(self):
        q = Queue(5)
        q.change(1, 8, 0)
        q.pop(2, 8)
        q.start(3, 8)
        q.change(4, 16, 0)
        self.assertEqual(check(q.returns, 8)["counts"]["truncated"], 1)
        self.assertEqual(check(q.returns, 9)["counts"]["timeout"], 1)
        self.assertEqual(check(q.wait, 10)["counts"]["timeout"], 1)

    def test_wrong_event(self):
        q = Queue(5)
        q.change(1, 8, 0)
        with self.assertRaises(ValueError):
            q.change(2, 8, 0)
        with self.assertRaises(ValueError):
            q.pop(3, 16)
        q.pop(4, 8)
        with self.assertRaises(ValueError):
            q.start(5, 16)

    def test_running_then_predecessor(self):
        q = Queue(100)
        q.change(1, 8, 0)
        q.pop(2, 8)
        q.start(3, 8)
        q.change(4, 16, 0)
        q.change(5, 8, 0)
        q.change(6, 8, 1)
        open_wait = q.delays_at(7)
        self.assertEqual(open_wait["running"]["clocks"], 4)
        self.assertEqual(open_wait["unfinished"][1]["parts"][0]["enqueue"], 1)
        q.finish(8)
        q.pop(9, 16)
        q.start(10, 16)
        q.finish(14)
        q.pop(15, 8)
        q.start(17, 8)
        report = q.delays_at(18)
        w = report["worst"]
        self.assertEqual((w["ahead"], w["clocks"]), (1, 12))
        self.assertEqual([(p["kind"], p["clocks"]) for p in w["parts"]],
                         [("residual", 3), ("dispatch", 2), ("handler", 4), ("dispatch", 3)])
        self.assertEqual(report["unfinished"], [])
        self.assertEqual(report["running"]["enqueue"], 5)

    def test_popped_predecessor_and_cancelled_queue_entry(self):
        q = Queue(100)
        q.change(1, 8, 0)
        q.pop(2, 8)
        q.change(3, 16, 0)
        q.change(4, 24, 0)
        q.change(5, 16, 1, remove=True)
        q.start(6, 8)
        q.finish(10)
        q.pop(11, 24)
        q.start(12, 24)
        w = q.delays_at(13)["worst"]
        self.assertEqual(w["ahead"], 2)
        self.assertEqual([p["enqueue"] for p in w["parts"]], [1, 1, 4])
        self.assertEqual(sum(p["clocks"] for p in w["parts"]), 8)
