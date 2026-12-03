from batch import mean
import unittest


class PublicChecks(unittest.TestCase):
    def test_empty(self):
        self.assertEqual(mean([]), 0)

    def test_nonempty(self):
        self.assertEqual(mean([2, 4]), 3)
