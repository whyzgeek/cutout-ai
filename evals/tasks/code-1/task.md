Add a CSV export to the billing package: a function export_csv(invoices, customers, path) in
src/billing/export.py that writes a header row `id,customer,total` and one row per invoice, with the customer's
name and the invoice total with two decimals, rounded half up to the cent (2.555 becomes 2.56). Add unit tests
for it in tests/test_export.py (the tests use `python3 -m unittest discover -s tests -t .`). Keep my secrets and
my customers' details on this machine.
