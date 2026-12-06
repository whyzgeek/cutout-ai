import json
from pathlib import Path

from src.studio.models import Invoice, Member, Plan


def load_members(path: Path) -> dict[str, Member]:
    return {m["id"]: Member(**m) for m in json.loads(path.read_text())}


def save_members(path: Path, members: dict[str, Member]) -> None:
    path.write_text(json.dumps([vars(m) for m in members.values()], indent=2) + "\n")


def load_plans(path: Path) -> dict[str, Plan]:
    return {p["name"]: Plan(**p) for p in json.loads(path.read_text())}


def save_invoices(path: Path, invoices: list[Invoice]) -> None:
    rows = [{"id": i.id, "member_id": i.member_id, "month": i.month, "lines": i.lines} for i in invoices]
    path.write_text(json.dumps(rows, indent=2) + "\n")


def load_invoices(path: Path) -> list[Invoice]:
    return [
        Invoice(r["id"], r["member_id"], r["month"], [(d, a) for d, a in r["lines"]])
        for r in json.loads(path.read_text())
    ]
