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
