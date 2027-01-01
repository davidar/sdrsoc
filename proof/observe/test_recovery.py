# SPDX-License-Identifier: MIT
import unittest

from recovery import classify


class TestRecovery(unittest.TestCase):
    def test_fresh_service(self):
        attempts = [("a", 1, 5, True), ("a", 10, 20, False), ("b", 21, 25, True)]
        def verdict(extra):
            return classify(attempts + extra, 7, 9)["a"]["verdict"]
        self.assertEqual(verdict([]), "no_fresh_success_observed")
        self.assertEqual(verdict([("a", 19, 25, True)]), "no_fresh_success_observed")
        self.assertEqual(verdict([("a", 21, 25, True)]), "resumed")
        self.assertEqual(verdict([("a", 21, 25, True), ("a", 30, 40, False)]),
                         "no_fresh_success_observed")

    def test_straddle(self):
        self.assertEqual(classify([("a", 1, 7, True), ("a", 10, 12, True)], 7, 9)
                         ["a"]["verdict"], "no_prior_success")
