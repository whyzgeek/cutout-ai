"""Budgets and spending (R4.4): per task, per day (all profiles) and per profile per day.

Money for priced profiles, priced from the profile's own rates (M0: a custom provider reports no cost over
ACP): input and cache-read tokens at `price_in`, output and reasoning tokens at `price_out`, which errs high
when a harness counts cache reads inside its input tokens. Turns and wall time for subscriptions. Spending is
kept in `.cutout/spend.json`, so day budgets hold across restarts.
"""

from __future__ import annotations

import json
import threading
from datetime import date
from pathlib import Path
from typing import Any

from cutout.config import STATE_DIR, Budget, Config, ConfigError, Profile

UNITS = ("usd", "turns", "seconds")


def _units(profile: Profile) -> tuple[str, ...]:
    return ("usd",) if not profile.subscription else ("turns", "seconds")


class Budgets:
    def __init__(self, cfg: Config, project: Path) -> None:
        self.cfg = cfg
        self.path = project / STATE_DIR / "spend.json"
        self._lock = threading.Lock()
        try:
            data = json.loads(self.path.read_text()) if self.path.exists() else {}
        except (OSError, ValueError) as e:
            raise ConfigError(f"{self.path}: the spending record is unreadable ({e})") from None
        self.days: dict[str, dict[str, dict[str, float]]] = data.get("days", {})  # day -> profile -> spend
        self.tasks: dict[str, dict[str, float]] = data.get("tasks", {})

    def record(
        self, task: str, pid: str, profile: Profile, usage: dict[str, Any] | None, seconds: float
    ) -> dict[str, float]:
        """Add one turn's cost; returns it, in the profile's units."""
        cost: dict[str, float] = {"turns": 1}
        if profile.subscription:
            cost["seconds"] = round(seconds, 1)
        else:
            u = usage or {}
            tokens_in = (
                u.get("input_tokens", 0)
                + (u.get("cached_read_tokens") or 0)
                + (u.get("cached_write_tokens") or 0)
            )
            tokens_out = u.get("output_tokens", 0) + (u.get("thought_tokens") or 0)
            cost["usd"] = round(
                (tokens_in * (profile.price_in or 0) + tokens_out * (profile.price_out or 0)) / 1e6, 6
            )
        with self._lock:
            for bucket in (
                self.days.setdefault(self._today(), {}).setdefault(pid, {}),
                self.tasks.setdefault(task, {}),
            ):
                for unit, value in cost.items():
                    bucket[unit] = round(bucket.get(unit, 0) + value, 6)
            self._save()
        return cost

    def reached(self, task: str, pid: str, profile: Profile) -> list[str]:
        """Budgets this delegation has used up, in words for the user."""
        budgets = self.cfg.budgets
        checks = [
            (f"profile {pid} today", budgets.profiles.get(pid), self._spent_profile(pid)),
            ("today, all profiles", budgets.day, self._spent_day()),
            (f"task {task}", budgets.task, self.tasks.get(task, {})),
        ]
        found = []
        for name, budget, spent in checks:
            if budget is None:
                continue
            for unit in _units(profile):
                limit = getattr(budget, unit)
                if limit is not None and spent.get(unit, 0) >= limit:
                    found.append(f"{name}: {_show(unit, spent.get(unit, 0), limit)}")
        return found

    def shared(self, task_a: str, pid_a: str, task_b: str, pid_b: str) -> bool:
        """Two delegations count against the same budget: they run one at a time, so a budget can be overrun
        by one turn at most (a turn's cost is known only when it ends)."""
        budgets = self.cfg.budgets
        return (
            budgets.day is not None
            or (task_a == task_b and budgets.task is not None)
            or (pid_a == pid_b and pid_a in budgets.profiles)
        )

    def left(self, pid: str) -> dict[str, float] | None:
        """What's left of the profile's own budget today, for `profiles()`."""
        budget = self.cfg.budgets.profiles.get(pid)
        if budget is None:
            return None
        spent = self._spent_profile(pid)
        return {
            unit: round(max(0.0, limit - spent.get(unit, 0)), 6)
            for unit in UNITS
            if (limit := getattr(budget, unit)) is not None
        }

    def seconds_left(self, task: str, pid: str, profile: Profile) -> float | None:
        """The tightest time budget left for a subscription turn, if any."""
        if not profile.subscription:
            return None
        budgets = self.cfg.budgets
        lefts = [
            budget.seconds - spent.get("seconds", 0)
            for budget, spent in (
                (budgets.profiles.get(pid), self._spent_profile(pid)),
                (budgets.day, self._spent_day()),
                (budgets.task, self.tasks.get(task, {})),
            )
            if isinstance(budget, Budget) and budget.seconds is not None
        ]
        return max(0.0, min(lefts)) if lefts else None

    def usd_left(self, task: str, pid: str, profile: Profile) -> float | None:
        """The tightest money budget left for a priced profile's turn, if any."""
        if profile.subscription:
            return None
        budgets = self.cfg.budgets
        lefts = [
            budget.usd - spent.get("usd", 0)
            for budget, spent in (
                (budgets.profiles.get(pid), self._spent_profile(pid)),
                (budgets.day, self._spent_day()),
                (budgets.task, self.tasks.get(task, {})),
            )
            if isinstance(budget, Budget) and budget.usd is not None
        ]
        return max(0.0, min(lefts)) if lefts else None

    def _spent_profile(self, pid: str) -> dict[str, float]:
        return self.days.get(self._today(), {}).get(pid, {})

    def _spent_day(self) -> dict[str, float]:
        total: dict[str, float] = {}
        for spent in self.days.get(self._today(), {}).values():
            for unit, value in spent.items():
                total[unit] = total.get(unit, 0) + value
        return total

    @staticmethod
    def _today() -> str:
        return date.today().isoformat()

    def _save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps({"days": self.days, "tasks": self.tasks}, indent=1))
        tmp.replace(self.path)


def _show(unit: str, spent: float, limit: float) -> str:
    if unit == "usd":
        return f"spent ${spent:.2f} of ${limit:.2f}"
    return f"{spent:g} of {limit:g} {unit}"
