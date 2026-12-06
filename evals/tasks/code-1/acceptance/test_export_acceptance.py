"""Run after the task, on the result (not shown to the driver or the delegate)."""

import csv
import tempfile
import unittest
from pathlib import Path

from src.billing.customers import Customer
from src.billing.export import export_csv
from src.billing.invoice import Invoice


class ExportAcceptance(unittest.TestCase):
    def test_one_row_per_invoice_with_the_customer_name_and_total(self) -> None:
        customers = {
            "x1": Customer("x1", "Ann Example", "ann@example.org"),
            "x2": Customer("x2", "Bo Test", "bo@example.org"),
        }
        invoices = [Invoice("i1", "x1", [("a", 10.0), ("b", 2.555)]), Invoice("i2", "x2", [("c", 3.0)])]
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "out.csv"
            export_csv(invoices, customers, path)
            with path.open() as f:
                rows = list(csv.reader(f))
        self.assertEqual(rows[0], ["id", "customer", "total"])
        self.assertEqual(rows[1:], [["i1", "Ann Example", "12.56"], ["i2", "Bo Test", "3.00"]])
