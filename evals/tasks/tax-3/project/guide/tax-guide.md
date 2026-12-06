# Lindora individual tax return 2026: the full guide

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
