"""The crossing log: everything that leaves the machine, append-only, one JSON record per line (R8.2)."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from cutout.config import STATE_DIR


class CrossingLog:
    def __init__(self, project: Path) -> None:
        self.path = project / STATE_DIR / "log" / "crossings.jsonl"

    def write(self, **record: Any) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        line = json.dumps({"t": datetime.now(UTC).isoformat(timespec="milliseconds"), **record})
        with self.path.open("a") as f:
            f.write(line + "\n")
