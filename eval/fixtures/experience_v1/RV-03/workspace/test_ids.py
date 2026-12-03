from app.importer import import_id
from app.outbound import normalize
import unittest


class PublicChecks(unittest.TestCase):
    def test_import(self):
        self.assertEqual(import_id(" 0042 "), "0042")

    def test_export(self):
        self.assertEqual(normalize("0042"), "42")
