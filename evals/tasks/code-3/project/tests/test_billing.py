import unittest

from src.studio.billing import monthly_invoices
from src.studio.models import Member, Plan
from src.studio.report import revenue_by_plan


class BillingTest(unittest.TestCase):
    def test_one_invoice_per_member(self) -> None:
        members = {"m1": Member("m1", "Ann Example", "a@example.org", "+1-555-0100", "monthly")}
        plans = {"monthly": Plan("monthly", 49.0)}
        [invoice] = monthly_invoices(members, plans, "2026-04")
        self.assertEqual((invoice.id, invoice.total()), ("2026-04-m1", 49.0))
        self.assertEqual(revenue_by_plan([invoice], members), {"monthly": 49.0})
