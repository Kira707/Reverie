from datetime import date
from exporter import fmt
import unittest


class PublicChecks(unittest.TestCase):
    def test_january(self):
        self.assertEqual(fmt(date(2026, 1, 2)), "2026-01-02")

    def test_december(self):
        self.assertEqual(fmt(date(2025, 12, 31)), "2025-12-31")
