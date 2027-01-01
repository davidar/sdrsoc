# SPDX-License-Identifier: MIT
import unittest

from service import observe, passed
from test_monitor import sample


def scenario():
    p = dict(lane=1, key=0x1001, src=54, prop=None, start=1, last=4, gap=1,
             words=[1, 1, 16, 256], reply_length=15, effect="0x11")
    rows = [sample(t, host=1, host_cmd=w, accept=1) for t, w in enumerate(p["words"], 1)]
    rows += [sample(t, read=1, hci=w) for t, w in enumerate(p["words"], 5)]
    rows += [sample(9, put=1, data=17), sample(10, pop=1, ready=1, level=1, head=17,
                                             cpu=1, take=1, passed=1, out=17)]
    event = bytes([4, 14, 12, 1, 1, 16, 0]) + bytes(8)
    rows += [sample(t, valid=1, word=54 << 26 | 1 << 24 | w) for t, w in enumerate(event, 11)]
    rows.append(sample(26, valid=1, word=54 << 26 | 2 << 24 | len(event)))
    return p, rows


class TestService(unittest.TestCase):
    def test_silent_firmware(self):
        probe, rows = scenario()
        report = observe([probe], rows[:4], 30, 22)
        self.assertFalse(passed(report))
        self.assertEqual(report["requests"][0]["stage"], "unread")
        self.assertEqual(report["hci"]["counts"]["timeout"], 1)

    def test_reply_without_effect(self):
        probe, rows = scenario()
        report = observe([probe], rows[:8] + rows[10:], 30, 22)
        self.assertFalse(passed(report))
        self.assertEqual(report["hci"]["status"], "ok")
        self.assertEqual(report["effects"]["counts"]["timeout"], 1)

    def test_effect_without_reply(self):
        probe, rows = scenario()
        report = observe([probe], rows[:10], 30, 22)
        self.assertFalse(passed(report))
        self.assertEqual(report["requests"][0]["stage"], "unanswered")
        self.assertEqual(report["effects"]["status"], "ok")

    def test_gate_refusal(self):
        probe, rows = scenario()
        self.assertTrue(passed(observe([probe], rows, 30, 22)))
        rows[9] = rows[9]._replace(passed=0)
        report = observe([probe], rows, 30, 22)
        self.assertFalse(passed(report))
        self.assertEqual(report["effects"]["outcomes"], {"refused": 1})

    def test_old_command_cannot_satisfy_new_request(self):
        probe, rows = scenario()
        rows[4] = rows[4]._replace(put=1, data=17)
        rows[5:8] = [r._replace(level=1, head=17, ready=1) for r in rows[5:8]]
        del rows[8]
        rows[8] = rows[8]._replace(clock=9)
        self.assertFalse(passed(observe([probe], rows, 30, 22)))

    def test_missing_input(self):
        probe, rows = scenario()
        with self.assertRaises(ValueError):
            observe([probe], rows[1:], 30, 22)

    def test_repeated_effect(self):
        from service import effects
        probe, rows = scenario()
        probes = [probe, dict(probe, last=14, key=2)]
        consumed = {(1, probe["key"]): 8, (1, 2): 18}
        later = [r._replace(clock=r.clock+10) for r in rows[8:10]]
        result = effects(probes, consumed, rows[:10]+later, 40, 20, {})
        self.assertEqual(result["outcomes"], {"ok": 2})
        with self.assertRaisesRegex(ValueError, "ambiguous"):
            effects(probes, consumed, later, 40, 20, {})
