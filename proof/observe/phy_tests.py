# SPDX-License-Identifier: MIT
"""Extra tests with the simulation environment on PYTHONPATH."""
import unittest

import numpy as np

from phy import air_check, occupied_channel, plan, received, hdlc
from test_monitor import sample


def frame(body):
    return body + hdlc.psdu_fcs(body)


class TestRadio(unittest.TestCase):
    air = [dict(first=1, last=5, seq=65, channel=13, mpdu="618841")]
    data = frame(bytes.fromhex("618841"))
    ack = frame(bytes.fromhex("020041"))

    def test_independent_obligations(self):
        rows = [(6, "receiver", 13, self.data), (7, "forward", 13, self.data),
                (8, "ack", 13, self.ack)]
        report = air_check(self.air, rows, 12, 3)
        for name in report:
            self.assertEqual(report[name]["outcomes"], {"ok": 1})
        duplicate = air_check(self.air, rows + rows[-1:], 12, 3)
        self.assertEqual(duplicate["ack"]["counts"]["unmatched"], 1)
        tx = dict(set=113, value="050041885700000d", last=6, status_reply=True)
        absent = air_check(self.air, rows, 12, 3, [tx])
        self.assertEqual(absent["transmit"]["counts"]["timeout"], 1)

    def test_mismatch(self):
        for ch, body, reason in [(16, self.data, "wrong_channel"),
                                 (13, self.data[:-1]+bytes([self.data[-1]^1]), "wrong_frame")]:
            result = air_check(self.air, [(7, "forward", ch, body)], 12, 3)
            self.assertEqual(result["forward"]["outcomes"], {reason: 1})
        with self.assertRaises(ValueError):
            air_check(self.air, [(7, "ack", 13, frame(b"\x02\x00B"))], 12, 3)
        with self.assertRaises(ValueError):
            air_check(self.air * 2, [], 12, 3)

    def test_hardware_crc(self):
        rows = [sample(1, valid=1, word=2 << 26 | 2 << 24)]
        with self.assertRaisesRegex(ValueError, "CRC"):
            list(received(rows, 54))

    def test_carrier(self):
        offsets = [(13, -14), (16, 1)]
        ticks = np.arange(600)*2
        tone = np.exp(2j*np.pi*ticks/120)
        self.assertEqual(occupied_channel(list(zip(ticks, tone)), offsets), (16, 1))
        for values in (np.zeros_like(tone), tone**8):
            with self.assertRaises(ValueError):
                occupied_channel(list(zip(ticks, values)), offsets)
        with self.assertRaises(ValueError):
            occupied_channel([(2, 1), (5, 1)], offsets)

    def test_revisit(self):
        requests, air = plan([13, 13, 16, 13])
        self.assertEqual([f["configure"] for f in air], [True, False, True, True])
        self.assertEqual([r["effect"] for r in requests if "effect" in r],
                         ["0x11000102", "0x11000105", "0x11000102"])


if __name__ == "__main__":
    unittest.main()
