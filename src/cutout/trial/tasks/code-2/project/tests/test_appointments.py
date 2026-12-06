import tempfile
import unittest
from datetime import datetime
from pathlib import Path

from src.clinic.appointments import load


class AppointmentsTest(unittest.TestCase):
    def test_load(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "a.csv"
            path.write_text("id,patient_id,start\na1,p1,2026-01-05T09:30\n")
            [a] = load(path)
        self.assertEqual((a.id, a.patient_id, a.start), ("a1", "p1", datetime(2026, 1, 5, 9, 30)))
