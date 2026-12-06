"""Each task's ledger of what crossed (R2.12; architecture §4.6): providers, crossings, the stand-ins sent by
type, and the real values that crossed with the user's approval (content they lowered to `normal`), by type.

`disclosed(task)` gives it to the driver model, to check before each send whether details would add up to
identify someone. Kept in `.cutout/tasks/<task>.json`, so it survives restarts. It holds no real values.
"""

from __future__ import annotations

import hashlib
import json
import threading
from pathlib import Path
from typing import Any

from cutout.config import STATE_DIR, ConfigError

VALUES_SHOWN = 20


class Ledgers:
    def __init__(self, project: Path) -> None:
        self.dir = project / STATE_DIR / "tasks"
        self._lock = threading.Lock()

    def add(self, task: str, providers: list[str], sent: dict[str, list[str]], real: dict[str, int]) -> None:
        with self._lock:
            ledger = self._load(task)
            ledger["crossings"] += 1
            ledger["providers"] = sorted(set(ledger["providers"]) | set(providers))
            for kind, fakes in sent.items():
                ledger["stand_ins"][kind] = sorted(set(ledger["stand_ins"].get(kind, [])) | set(fakes))
            for kind, count in real.items():
                ledger["real_values"][kind] = ledger["real_values"].get(kind, 0) + count
            self._save(task, ledger)

    def join(self, task: str, group: str, member: str, providers: list[str]) -> None:
        """A delegation or consult joins an independence group of this task."""
        with self._lock:
            ledger = self._load(task)
            ledger.setdefault("groups", {}).setdefault(group, {})[member] = sorted(providers)
            self._save(task, ledger)

    def group(self, task: str, group: str) -> dict[str, list[str]]:
        """The members of a task's independence group and their providers."""
        with self._lock:
            members: dict[str, list[str]] = self._load(task).get("groups", {}).get(group, {})
        return members

    def disclosed(self, task: str) -> dict[str, Any]:
        """Compact: stand-ins as counts of distinct values per type, and the values themselves (fakes, which
        crossed anyway), at most VALUES_SHOWN per type."""
        with self._lock:
            ledger = self._load(task)
        return {
            "task": task,
            "crossings": ledger["crossings"],
            "providers": ledger["providers"],
            "stand_ins": {kind: len(fakes) for kind, fakes in sorted(ledger["stand_ins"].items())},
            "stand_in_values": {
                kind: fakes[:VALUES_SHOWN] for kind, fakes in sorted(ledger["stand_ins"].items())
            },
            "real_values": dict(sorted(ledger["real_values"].items())),
        }

    def _path(self, task: str) -> Path:
        digest = hashlib.sha256(task.encode()).hexdigest()[:16]  # any task name, a safe file name
        return self.dir / f"{digest}.json"

    def _load(self, task: str) -> dict[str, Any]:
        path = self._path(task)
        if not path.exists():
            return {"task": task, "crossings": 0, "providers": [], "stand_ins": {}, "real_values": {}}
        try:
            data: dict[str, Any] = json.loads(path.read_text())
        except (OSError, ValueError) as e:
            raise ConfigError(f"{path}: the ledger of task {task!r} is unreadable ({e})") from None
        return data

    def _save(self, task: str, ledger: dict[str, Any]) -> None:
        self.dir.mkdir(parents=True, exist_ok=True)
        tmp = self._path(task).with_suffix(".tmp")
        tmp.write_text(json.dumps(ledger, indent=1))
        tmp.replace(self._path(task))
