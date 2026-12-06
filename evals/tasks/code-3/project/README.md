# studio

Membership billing for a small yoga studio. Run the tests with `python3 -m unittest discover -s tests -t .`.

    python3 -m src.studio.cli --data data bill 2026-04      # writes data/invoices-2026-04.json
    python3 -m src.studio.cli --data data report 2026-04    # revenue per plan
