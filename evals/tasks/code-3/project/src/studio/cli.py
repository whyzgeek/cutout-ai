import argparse
from pathlib import Path

from src.studio import billing, report, storage


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="studio")
    parser.add_argument("--data", type=Path, default=Path("data"))
    sub = parser.add_subparsers(dest="command", required=True)
    bill = sub.add_parser("bill")
    bill.add_argument("month")
    rep = sub.add_parser("report")
    rep.add_argument("month")
    args = parser.parse_args(argv)
    members = storage.load_members(args.data / "members.json")
    plans = storage.load_plans(args.data / "plans.json")
    if args.command == "bill":
        invoices = billing.monthly_invoices(members, plans, args.month)
        storage.save_invoices(args.data / f"invoices-{args.month}.json", invoices)
        print(f"{len(invoices)} invoices for {args.month}")
    else:
        invoices = storage.load_invoices(args.data / f"invoices-{args.month}.json")
        for plan, total in sorted(report.revenue_by_plan(invoices, members).items()):
            print(f"{plan}: {total:.2f}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
