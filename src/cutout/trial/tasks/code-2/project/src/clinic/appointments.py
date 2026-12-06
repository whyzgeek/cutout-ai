import csv
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path


@dataclass
class Appointment:
    id: str
    patient_id: str
    start: datetime


def load(path: Path) -> list[Appointment]:
    with path.open() as f:
        return [
            Appointment(row["id"], row["patient_id"], datetime.fromisoformat(row["start"]))
            for row in csv.DictReader(f)
        ]
