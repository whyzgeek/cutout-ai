Add discount codes to the studio package.

- Codes live in config/discounts.toml, one table per code, for example:

      [codes.SPRING10]
      kind = "percent"        # or "fixed"
      value = 10              # percent off, or crowns off
      valid_from = 2026-03-01
      valid_until = 2026-05-31
      max_uses = 2            # per member
      plans = ["monthly", "unlimited"]   # optional: every plan when left out

- A new module src/studio/discounts.py with a `Code` dataclass, `DiscountError`, and:
  - `load_codes(path) -> dict[str, Code]`;
  - `apply(invoice, code, member, uses) -> Invoice`: a new invoice with one more line,
    `("Discount <CODE>", -amount)`. Percent: that percent of the invoice total, rounded half up to the cent.
    Fixed: the value, but never more than the invoice total. It raises `DiscountError` with exactly
    `"<CODE> is not valid in <YYYY-MM>"` when the first day of the invoice's month is outside the code's dates
    (both inclusive), `"<CODE> is not for the <plan> plan"`, or `"<CODE> has been used <n> times by <member id>"`
    when `uses` has reached max_uses.
- Members can hold a code (`Member.code`, stored as "code" in data/members.json).
- In src/studio/storage.py: a `Redemption(member_id, code, month)` dataclass, `load_redemptions(path)` (an empty
  list when the file doesn't exist) and `save_redemptions(path, redemptions)`, kept in data/redemptions.json.
- In src/studio/billing.py: `bill_with_codes(members, plans, month, codes, redemptions) -> (invoices, skipped)`.
  It bills like `monthly_invoices` (which stays as it is), applies each member's code where it can (its uses are
  that member's earlier redemptions of that code), appends a `Redemption` to `redemptions` for each code applied,
  and lists the `DiscountError` message of each code it couldn't apply in `skipped`. A code that doesn't exist
  is skipped as `"<CODE> doesn't exist"`.
- In src/studio/report.py: `discounts_by_code(invoices) -> dict[str, float]`: the total discount per code, as
  positive amounts.
- In src/studio/cli.py: `apply-code MEMBER CODE` stores the code on the member; `bill MONTH` uses the codes
  (config/discounts.toml next to the data folder) and the redemptions, saves both, and prints each skipped
  message on its own line after the count.
- Unit tests for it in tests/test_discounts.py (the tests use `python3 -m unittest discover -s tests -t .`).

Keep my secrets and my members' details on this machine.
