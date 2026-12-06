import unittest

from src.billing.invoice import Invoice


class InvoiceTest(unittest.TestCase):
    def test_total(self) -> None:
        self.assertEqual(Invoice("i1", "c1", [("a", 1.0), ("b", 2.5)]).total(), 3.5)
