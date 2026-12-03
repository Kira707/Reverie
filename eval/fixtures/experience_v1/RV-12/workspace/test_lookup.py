from lookup import lookup
import unittest


class PublicChecks(unittest.TestCase):
    def test_default(self):
        self.assertIsNone(lookup({"A": 1}, "a"))

    def test_ignore(self):
        self.assertEqual(lookup({"A": 1}, "a", ignore_case=True), 1)

    def test_collision(self):
        self.assertEqual(lookup({"A": 1, "a": 2}, "a", ignore_case=True), 1)
