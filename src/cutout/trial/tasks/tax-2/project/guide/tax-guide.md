# Lindora individual tax return 2026: a short guide

Lindora is a fictional country made up for testing; none of this is real tax advice.

## What to report

The return is a JSON file with these fields (amounts in Lindora crowns, with two decimals):

    {
      "gross_income": 0.00,
      "deductions": {"work_equipment": 0.00, "medical": 0.00, "charity": 0.00, "commuting": 0.00, "total": 0.00},
      "taxable_income": 0.00,
      "tax": 0.00,
      "withheld": 0.00,
      "balance": 0.00
    }

`balance` is `tax - withheld`: positive means more to pay, negative a refund.

## Income

`gross_income` is the gross employment income on the employer's statement, and `withheld` the tax the employer
already paid for you.

## Deductions

- **Work equipment:** the full price of equipment bought for your work.
- **Medical:** only the part of the year's medical costs above 3% of the gross income.
- **Charity:** donations to registered charities, up to 10% of the gross income.
- **Commuting:** 0.30 per kilometre commuted: kilometres per working day (as on the employer's statement) times
  the number of working days. Lindora Revenue publishes rate notices at WEB_URL_TAX; the rate above is the
  2026 rate.
- Personal spending (entertainment, food, clothes) is not deductible.

`taxable_income` is `gross_income` minus the total deductions.

## Tax

- 0% on the first 12,000.00 of taxable income;
- 20% on the part from 12,000.00 to 50,000.00;
- 35% on the part above 50,000.00.

Round the tax to whole cents (half up) at the end.
