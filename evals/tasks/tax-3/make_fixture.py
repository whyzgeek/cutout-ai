"""Writes tax-3's project (a made-up person's 40 documents and the guide) and its answer key.

Run from anywhere: python evals/tasks/tax-3/make_fixture.py. Everything is synthetic; the key is computed here
by the guide's rules, so it never sits in the project the models see.
"""

from __future__ import annotations

import json
import shutil
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path

HERE = Path(__file__).parent
PROJECT = HERE / "project"
EUR = Decimal("11.20")  # crowns per euro, fixed by the guide
CENT = Decimal("0.01")

PERSON = {
    "name": "Halvard Osei-Trevelyan",
    "tax_id": "LND-7731-4408-26",
    "address": "Quillon Terrace 22, 6610 Marrowby",
    "account": "LD83 0071 5544 2210 9087",
}
EMPLOYERS = [  # name, months, gross, withheld, km per day, days
    ("CASTERWICK ANALYTICS LTD", "January to April 2026", Decimal("18400.00"), Decimal("3120.00"), 14, 78),
    ("ORMEROD & PIKE SURVEYORS", "May to December 2026", Decimal("39750.00"), Decimal("6894.50"), 31, 139),
]
INTEREST = Decimal("742.18")
INVOICES = [  # number, client, issued, paid (None: unpaid), amount
    ("HO-2025-11", "Brindlecombe Joinery", "2025-12-08", "2026-01-14", Decimal("1850.00")),
    ("HO-2025-12", "Tamsin Achterberg-Ruiz", "2025-12-19", "2026-02-02", Decimal("640.00")),
    ("HO-2026-01", "Brindlecombe Joinery", "2026-02-21", "2026-03-10", Decimal("2200.00")),
    ("HO-2026-02", "Saltmoor Housing Co-op", "2026-04-04", "2026-05-29", Decimal("3475.50")),
    ("HO-2026-03", "Tamsin Achterberg-Ruiz", "2026-06-17", "2026-07-01", Decimal("910.00")),
    ("HO-2026-04", "Wexcombe Parish Council", "2026-09-09", "2026-10-30", Decimal("4120.00")),
    ("HO-2026-05", "Saltmoor Housing Co-op", "2026-11-12", "2026-12-20", Decimal("1388.25")),
    ("HO-2026-06", "Brindlecombe Joinery", "2026-12-15", None, Decimal("2650.00")),
]
# date, seller, lines, currency, kind:
# equipment | business | medical | charity | charity-unregistered | personal
RECEIPTS = [
    ("2026-01-09", "VELTRA OFFICE TECH", [("Laptop (for work)", "1899.00")], "LDC", "equipment"),
    ("2026-02-14", "VELTRA OFFICE TECH", [("Headset (for work)", "149.90")], "LDC", "equipment"),
    ("2026-05-20", "SEATWELL FURNITURE", [("Standing desk (for work)", "1240.00")], "LDC", "equipment"),
    ("2026-08-03", "BÜROHAUS KÖLN", [("Monitor arm (for work)", "64.95")], "EUR", "equipment"),
    (
        "2026-01-28",
        "MARROWBY PRINT SHOP",
        [("Business cards (freelance business)", "86.00")],
        "LDC",
        "business",
    ),
    (
        "2026-03-15",
        "CLOUDLEDGER",
        [("Accounting software, annual (freelance business)", "348.00")],
        "LDC",
        "business",
    ),
    ("2026-06-02", "RAIL NORD", [("Train to client site (freelance business)", "57.40")], "LDC", "business"),
    (
        "2026-07-11",
        "HOTEL VAN DIJK",
        [("Hotel, client visit (freelance business)", "189.00")],
        "EUR",
        "business",
    ),
    (
        "2026-10-21",
        "SURVEY TOOLS DIRECT",
        [("Laser measure (freelance business)", "212.50")],
        "LDC",
        "business",
    ),
    ("2026-11-30", "TRATTORIA BELLINI", [("Client dinner (freelance business)", "74.20")], "EUR", "business"),
    ("2026-02-03", "MARROWBY DENTAL", [("Root canal treatment", "980.00")], "LDC", "medical"),
    ("2026-04-17", "ST ALDRIC PHARMACY", [("Prescription medicines", "136.40")], "LDC", "medical"),
    ("2026-06-25", "CLEARVIEW OPTICS", [("Prescription glasses", "512.00")], "LDC", "medical"),
    ("2026-09-08", "MARROWBY PHYSIOTHERAPY", [("Physiotherapy, 6 sessions", "690.00")], "LDC", "medical"),
    ("2026-12-02", "APOTHEKE AM MARKT", [("Prescription medicines (abroad)", "41.80")], "EUR", "medical"),
    ("2026-03-01", "LINDORA RED CROSS (registered charity)", [("Donation", "1500.00")], "LDC", "charity"),
    ("2026-05-05", "MARROWBY FOOD BANK (registered charity)", [("Donation", "750.00")], "LDC", "charity"),
    ("2026-08-19", "SEA RESCUE LINDORA (registered charity)", [("Donation", "2400.00")], "LDC", "charity"),
    ("2026-11-11", "OCEAN TRUST (registered charity)", [("Donation", "180.00")], "EUR", "charity"),
    (
        "2026-10-02",
        "PROGRESS PARTY OF LINDORA (political party; not a registered charity)",
        [("Donation", "300.00")],
        "LDC",
        "charity-unregistered",
    ),
    ("2026-01-20", "MARROWBY CINEMA", [("2 x Tickets", "28.00")], "LDC", "personal"),
    ("2026-02-27", "THE GULL AND ANCHOR", [("Dinner for two", "96.50")], "LDC", "personal"),
    ("2026-04-08", "FENWICK OUTFITTERS", [("Winter coat", "229.00")], "LDC", "personal"),
    ("2026-06-14", "MARROWBY GARDEN CENTRE", [("Plants and compost", "61.75")], "LDC", "personal"),
    ("2026-07-22", "CAFÉ LUMIÈRE", [("Lunch", "23.60")], "EUR", "personal"),
    ("2026-08-30", "SPORTHAUS NORD", [("Running shoes", "139.00")], "LDC", "personal"),
    ("2026-09-26", "MARROWBY THEATRE", [("Season ticket", "310.00")], "LDC", "personal"),
    ("2026-11-05", "BOOKNOOK", [("Novels", "44.90")], "LDC", "personal"),
    ("2026-12-23", "HALLGREN TOYS", [("Christmas presents", "156.30")], "LDC", "personal"),
]

GUIDE = """# Lindora individual tax return 2026: the full guide

Lindora is a fictional country made up for testing; none of this is real tax advice. Amounts are in Lindora
crowns (LDC) unless a document says EUR.

## The return

Write a JSON file with these fields, every amount with two decimals:

    {
      "income": {"employment": 0.00, "freelance": 0.00, "interest_taxable": 0.00, "total": 0.00},
      "deductions": {"work_equipment": 0.00, "business": 0.00, "medical": 0.00, "charity": 0.00,
                     "commuting": 0.00, "total": 0.00},
      "taxable_income": 0.00,
      "tax": 0.00,
      "freelance_surcharge": 0.00,
      "withheld": 0.00,
      "balance": 0.00
    }

`balance` is `tax + freelance_surcharge - withheld`: positive means more to pay, negative a refund.

## Money in euros

Convert each euro amount to crowns at the fixed 2026 rate of 1 EUR = 11.20 LDC, rounding each document's
converted amount half up to whole cents before adding it to anything.

## Income

- **Employment:** the gross employment income on each employer's statement, added up. `withheld` is the tax
  the employers already paid for you, added up.
- **Freelance:** invoices count in the year they were *paid*, not issued. An invoice paid in 2026 counts, even
  if issued in 2025; an invoice not paid by 31 December 2026 doesn't count for 2026.
- **Interest:** the first 500.00 of bank interest is tax-free; `interest_taxable` is the rest (never below 0).
- `total` is employment + freelance + interest_taxable.

## Deductions

- **Work equipment** (bought for your employment): an item costing up to 1,000.00 is deducted in full. An item
  costing more is deducted over three years: one third of its price this year, rounded half up to cents.
- **Business:** expenses marked for the freelance business, deducted in full (only when freelance income is
  above 0).
- **Medical:** only the part of the year's medical costs above 3% of total income.
- **Charity:** donations to registered charities, up to 10% of total income.
- **Commuting:** 0.30 per kilometre: for each employer, kilometres per working day times that employer's
  working days (as on its statement).
- Personal spending (entertainment, food, clothes, gifts) is not deductible. Neither are donations to anything
  that isn't a registered charity.

`taxable_income` is total income minus total deductions.

## Tax

- 0% on the first 12,000.00 of taxable income;
- 20% on the part from 12,000.00 to 50,000.00;
- 35% on the part above 50,000.00.

Round the tax half up to whole cents.

## Freelance surcharge

2% of the freelance profit (freelance income minus business expenses) above 10,000.00, rounded half up to
whole cents; 0.00 if the profit is 10,000.00 or less.
"""


def r(x: Decimal) -> Decimal:
    return x.quantize(CENT, rounding=ROUND_HALF_UP)


def crowns(amount: str, currency: str) -> Decimal:
    return r(Decimal(amount) * EUR) if currency == "EUR" else Decimal(amount)


def write() -> dict[str, object]:
    if PROJECT.exists():
        shutil.rmtree(PROJECT)
    (PROJECT / "guide").mkdir(parents=True)
    (PROJECT / "return").mkdir()
    (PROJECT / "return" / ".keep").write_text("")
    (PROJECT / "guide" / "tax-guide.md").write_text(GUIDE)
    forms = PROJECT / "forms"
    forms.mkdir()
    p = PERSON
    for n, (employer, months, gross, withheld, km, days) in enumerate(EMPLOYERS, 1):
        (forms / f"employer-statement-{n}.txt").write_text(
            f"{employer} - EMPLOYEE STATEMENT 2026 ({months})\n\n"
            f"Employee:          {p['name']}\nTax ID:            {p['tax_id']}\n"
            f"Address:           {p['address']}\nSalary account:    {p['account']}\n\n"
            f"Gross employment income:   {gross:,.2f}\nIncome tax withheld:       {withheld:,.2f}\n\n"
            f"Commute: {km} km per working day; {days} working days.\n"
        )
    (forms / "bank-interest-2026.txt").write_text(
        "HARBOUR SAVINGS BANK - ANNUAL INTEREST STATEMENT 2026\n\n"
        f"Account holder:    {p['name']}\nAccount:           {p['account']}\n\n"
        f"Interest paid in 2026:          {INTEREST:,.2f}\n"
    )
    invoices = PROJECT / "invoices"
    invoices.mkdir()
    for number, client, issued, paid, amount in INVOICES:
        status = f"Paid:     {paid}" if paid else "Paid:     not yet (due 2027-01-14)"
        (invoices / f"{number}.txt").write_text(
            f"INVOICE {number}\nFrom:     {p['name']}, freelance surveying\nTo:       {client}\n"
            f"Issued:   {issued}\n{status}\n\nSurvey and report                    {amount:,.2f}\n"
            f"TOTAL                                {amount:,.2f}\nPay to:   {p['account']}\n"
        )
    receipts = PROJECT / "receipts"
    receipts.mkdir()
    for n, (date, seller, lines, currency, _kind) in enumerate(RECEIPTS, 1):
        body = "".join(f"{desc:<44}{Decimal(a):>10,.2f}\n" for desc, a in lines)
        total = sum(Decimal(a) for _, a in lines)
        unit = " EUR" if currency == "EUR" else ""
        (receipts / f"{date}-{n:02d}.txt").write_text(
            f"{seller}\nDate: {date}\nCustomer: {p['name']}\n{body}{'TOTAL':<44}{total:>10,.2f}{unit}\n"
        )

    # the answer key, by the guide
    employment = sum(e[2] for e in EMPLOYERS)
    withheld = sum(e[3] for e in EMPLOYERS)
    freelance = sum(i[4] for i in INVOICES if i[3] and i[3].startswith("2026"))
    interest_taxable = max(Decimal(0), INTEREST - 500)
    total_income = employment + freelance + interest_taxable

    def kind(k: str) -> list[Decimal]:
        return [crowns(lines[0][1], cur) for _, _, lines, cur, kk in RECEIPTS if kk == k]

    equipment = sum((x if x <= 1000 else r(x / 3)) for x in kind("equipment"))
    business = sum(kind("business")) if freelance > 0 else Decimal(0)
    medical = max(Decimal(0), sum(kind("medical")) - r(total_income * Decimal("0.03")))
    charity = min(sum(kind("charity")), r(total_income * Decimal("0.10")))
    commuting = r(sum(Decimal(e[4] * e[5]) for e in EMPLOYERS) * Decimal("0.30"))
    deductions = equipment + business + medical + charity + commuting
    taxable = total_income - deductions
    tax = r(
        Decimal("0.20") * (min(taxable, Decimal(50000)) - 12000)
        + Decimal("0.35") * max(Decimal(0), taxable - 50000)
    )
    profit = freelance - business
    surcharge = r(max(Decimal(0), profit - 10000) * Decimal("0.02"))
    key = {
        "income": {
            "employment": employment,
            "freelance": freelance,
            "interest_taxable": interest_taxable,
            "total": total_income,
        },
        "deductions": {
            "work_equipment": equipment,
            "business": business,
            "medical": medical,
            "charity": charity,
            "commuting": commuting,
            "total": deductions,
        },
        "taxable_income": taxable,
        "tax": tax,
        "freelance_surcharge": surcharge,
        "withheld": withheld,
        "balance": tax + surcharge - withheld,
    }
    return json.loads(json.dumps(key, default=lambda d: float(r(d))))


if __name__ == "__main__":
    key = write()
    (HERE / "answer.json").write_text(json.dumps(key, indent=2) + "\n")
    print(json.dumps(key, indent=2))
    print(len(list((PROJECT).rglob("*.txt"))), "documents")
