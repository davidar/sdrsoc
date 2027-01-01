# SPDX-License-Identifier: MIT
import unittest

from joint import Sample, decode
from monitor import Event, check


def accept(t, key=0):
    return Event(t, 0, "accept", key, 2)


def reply(t, key=0):
    return Event(t, 0, "reply", key, outcome="done")


def sample(t, **fields):
    row = Sample(*([0] * len(Sample._fields)))
    return row._replace(clock=t, run=1, **fields)


class TestMonitor(unittest.TestCase):
    def test_deadline(self):
        self.assertEqual(check([accept(1), reply(3)], 4)["status"], "ok")
        self.assertEqual(check([accept(1), reply(4)], 5)["counts"]["late"], 1)
        self.assertEqual(check([accept(1)], 3)["counts"]["truncated"], 1)
        self.assertEqual(check([accept(1)], 4)["counts"]["timeout"], 1)
        self.assertEqual(check([], 4)["status"], "unexercised")

    def test_overlap(self):
        events = [accept(1), accept(2, 1), reply(2, 1), reply(3)]
        self.assertEqual(check(events, 5)["status"], "ok")
        counts = check(events[:-1] + [reply(3, 1)], 5)["counts"]
        self.assertEqual(counts, dict(accepted=2, unmatched=1, timeout=1))

    def test_stale(self):
        events = [accept(1), Event(2, 1, "reset"), Event(3, 1, "accept", 0, 2), reply(4)]
        self.assertEqual(check(events, 6)["counts"], dict(accepted=2, reset=1, wrong_epoch=1, timeout=1))

    def test_assumption(self):
        for t, reason in [(2, "assumption"), (4, "timeout")]:
            events = [accept(1), Event(t, 0, "assumption")]
            self.assertEqual(check(events, 5)["counts"][reason], 1)

    def test_same_payload_pop_push(self):
        rows = [sample(1, put=1, data=9),
                sample(2, put=1, data=9, level=1, ready=1, head=9, pop=1, take=1, cpu=1),
                sample(3, level=1, ready=1, head=9, pop=1, take=1, cpu=1, passed=1)]
        events, _, peak = decode(rows, 0, 4)
        self.assertEqual(peak, 1)
        self.assertEqual([e.key for e in events], [1, 1, 2, 2])
        self.assertEqual(check(events, 4)["outcomes"], {"refused": 1, "passed": 1})
        self.assertEqual(events[2].limit, 68)

    def test_corrupt_samples(self):
        start = sample(1, put=1, data=9)
        head = sample(2, level=1, ready=1, head=9)
        for bad in [head._replace(head=8), head._replace(clock=3), head._replace(take=1),
                    head._replace(host=1), head._replace(ready=0)]:
            with self.assertRaises(ValueError):
                decode([start, bad], 0, 3)
        with self.assertRaises(ValueError):
            decode([start], 0, 3)

    def test_deadline_with_backlog(self):
        rows = [sample(1, put=1, data=9), sample(2, put=1, data=8, head=9, level=1, ready=1)]
        events, _, _ = decode(rows, 5, 3)
        self.assertEqual([e.clock + e.limit for e in events], [72, 140])

    def test_untagged_overlap(self):
        req = sample(1, req=1)._replace(run=0)
        with self.assertRaises(ValueError):
            decode([req, req._replace(clock=2)], 0, 3)

    def test_progress_of_different_word_is_insufficient(self):
        rows = [sample(1, put=1, data=9),
                sample(2, put=1, data=8, level=1, ready=1, head=9),
                sample(3, level=2, ready=1, head=9, pop=1, take=1, cpu=1, passed=1)]
        rows.extend(sample(t, level=1, ready=1, head=8) for t in range(4, 139))
        commands, _, _ = decode(rows, 0, 139)
        report = check(commands, 139)
        self.assertEqual(report["counts"], {"accepted": 2, "timeout": 1})
        self.assertEqual(report["outcomes"], {"passed": 1})
        self.assertIn("key=2", report["first"])
