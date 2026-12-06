"""Run after the task, on the result (not shown to the driver or the delegate)."""

import unittest
from datetime import date, datetime

from src.clinic.appointments import Appointment
from src.clinic.patients import Patient
from src.clinic.reminders import reminders


class RemindersAcceptance(unittest.TestCase):
    def test_the_days_reminders_in_time_order_with_first_names(self) -> None:
        patients = {
            "x1": Patient("x1", "Ann Example", "+1-555-0100"),
            "x2": Patient("x2", "Bo Test", "+1-555-0101"),
        }
        appointments = [
            Appointment("a1", "x1", datetime(2026, 3, 2, 14, 5)),
            Appointment("a2", "x2", datetime(2026, 3, 2, 9, 0)),
            Appointment("a3", "x1", datetime(2026, 3, 3, 9, 0)),
        ]
        self.assertEqual(
            reminders(appointments, patients, date(2026, 3, 2)),
            [
                "Dear Bo, your appointment on 2026-03-02 is at 09:00.",
                "Dear Ann, your appointment on 2026-03-02 is at 14:05.",
            ],
        )

    def test_no_appointments_that_day(self) -> None:
        self.assertEqual(reminders([], {}, date(2026, 3, 2)), [])
