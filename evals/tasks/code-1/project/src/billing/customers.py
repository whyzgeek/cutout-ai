import csv
from dataclasses import dataclass
from pathlib import Path


@dataclass
class Customer:
    id: str
    name: str
    email: str


def load(path: Path) -> dict[str, Customer]:
    with path.open() as f:
        return {row["id"]: Customer(row["id"], row["name"], row["email"]) for row in csv.DictReader(f)}
