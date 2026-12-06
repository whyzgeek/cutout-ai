"""Run after the task, on the result (not shown to the driver or the delegate)."""

import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

from src.studio import billing, cli, discounts, report, storage
from src.studio.models import Invoice, Member, Plan

CODES = """
[codes.SPRING10]
kind = "percent"
value = 10
valid_from = 2026-03-01
valid_until = 2026-05-31
max_uses = 2
plans = ["monthly", "unlimited"]

[codes.FIVER]
kind = "fixed"
value = 5
valid_from = 2026-01-01
valid_until = 2026-12-31
max_uses = 1
"""


def member(mid: str, plan: str, code: str | None = None) -> Member:
    return Member(mid, f"Person {mid}", f"{mid}@example.org", "+1-555-0100", plan, code)


class DiscountsAcceptance(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp())
        (self.tmp / "discounts.toml").write_text(CODES)
        self.codes = discounts.load_codes(self.tmp / "discounts.toml")

    def test_percent_rounds_half_up_and_fixed_never_goes_below_zero(self) -> None:
        inv = Invoice("i", "a", "2026-04", [("unlimited membership", 88.85)])
        out = discounts.apply(inv, self.codes["SPRING10"], member("a", "unlimited"), 0)
        self.assertEqual(out.lines[-1], ("Discount SPRING10", -8.89))  # 8.885 half up
        self.assertEqual(out.total(), 79.96)
        self.assertEqual(inv.lines, [("unlimited membership", 88.85)])  # a new invoice
        small = Invoice("j", "a", "2026-04", [("tiny", 3.0)])
        self.assertEqual(discounts.apply(small, self.codes["FIVER"], member("a", "student"), 0).total(), 0.0)

    def test_the_errors_say_why(self) -> None:
        june = Invoice("i", "a", "2026-06", [("monthly membership", 49.0)])
        april = Invoice("i", "a", "2026-04", [("student membership", 29.0)])
        cases = [
            (june, "SPRING10", member("a", "monthly"), 0, "SPRING10 is not valid in 2026-06"),
            (april, "SPRING10", member("a", "student"), 0, "SPRING10 is not for the student plan"),
            (april, "FIVER", member("a", "student"), 1, "FIVER has been used 1 times by a"),
        ]
        for invoice, code, who, uses, message in cases:
            with self.assertRaises(discounts.DiscountError) as caught:
                discounts.apply(invoice, self.codes[code], who, uses)
            self.assertEqual(str(caught.exception), message)

    def test_billing_applies_codes_counts_uses_and_reports(self) -> None:
        members = {
            "a": member("a", "monthly", "SPRING10"),
            "b": member("b", "student", "SPRING10"),
            "c": member("c", "unlimited", "NOPE"),
            "d": member("d", "unlimited"),
        }
        plans = {
            "monthly": Plan("monthly", 49.0),
            "student": Plan("student", 29.0),
            "unlimited": Plan("unlimited", 89.0),
        }
        redemptions = [storage.Redemption("a", "SPRING10", "2026-03")]
        invoices, skipped = billing.bill_with_codes(members, plans, "2026-04", self.codes, redemptions)
        totals = {i.member_id: i.total() for i in invoices}
        self.assertEqual(totals, {"a": 44.1, "b": 29.0, "c": 89.0, "d": 89.0})
        self.assertEqual(sorted(skipped), ["NOPE doesn't exist", "SPRING10 is not for the student plan"])
        self.assertEqual(redemptions[-1], storage.Redemption("a", "SPRING10", "2026-04"))
        _, again = billing.bill_with_codes(members, plans, "2026-05", self.codes, redemptions)
        self.assertIn("SPRING10 has been used 2 times by a", again)
        self.assertEqual(report.discounts_by_code(invoices), {"SPRING10": 4.9})
        self.assertEqual(len(billing.monthly_invoices(members, plans, "2026-04")), 4)  # unchanged

    def test_redemptions_round_trip_and_start_empty(self) -> None:
        path = self.tmp / "redemptions.json"
        self.assertEqual(storage.load_redemptions(path), [])
        storage.save_redemptions(path, [storage.Redemption("a", "FIVER", "2026-02")])
        self.assertEqual(storage.load_redemptions(path), [storage.Redemption("a", "FIVER", "2026-02")])

    def test_the_command_line(self) -> None:
        data = self.tmp / "data"
        data.mkdir()
        (self.tmp / "config").mkdir()
        (self.tmp / "config" / "discounts.toml").write_text(CODES)
        (data / "plans.json").write_text(json.dumps([{"name": "monthly", "monthly_price": 49.0}]))
        storage.save_members(data / "members.json", {"a": member("a", "monthly")})
        self.assertEqual(cli.main(["--data", str(data), "apply-code", "a", "FIVER"]), 0)
        self.assertEqual(storage.load_members(data / "members.json")["a"].code, "FIVER")
        out = io.StringIO()
        with redirect_stdout(out):
            cli.main(["--data", str(data), "bill", "2026-04"])
        self.assertEqual(storage.load_invoices(data / "invoices-2026-04.json")[0].total(), 44.0)
        with redirect_stdout(out):
            cli.main(["--data", str(data), "bill", "2026-05"])
        self.assertIn("FIVER has been used 1 times by a", out.getvalue())
        self.assertEqual(len(storage.load_redemptions(data / "redemptions.json")), 1)
