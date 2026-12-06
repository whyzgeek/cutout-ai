"""The project's delegations as they ended, kept in the project state so `undo` works after the hub restarts
and from the command line (`cutout undo`).

`.cutout/delegations.json` (mode 600) holds a counter (ids go on across hub restarts, so `d3` today is never
`d3` from yesterday) and, per finished delegation: its task, where it could write (the write scope and any
approved writes outside it), its checkpoint, when it ended among the others, the scope as it left it (to tell
later changes), and whether it was undone.

Undo rules (one place for the driver tool and the command): not while an overlapping delegation runs; not
if a later delegation changed the same place and wasn't undone (undo that first); not if anything changed
since it ended, unless forced.
"""

from __future__ import annotations

import json
import threading
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from cutout.checkpoint import Checkpoint, Checkpoints
from cutout.config import STATE_DIR
from cutout.private import write_private


class UndoError(ValueError):
    """Undo can't go ahead; the message says why and what to do."""


@dataclass
class Past:
    id: str
    task: str
    writes: list[str]  # project-relative: the write scope and approved writes outside it
    checkpoint: dict[str, Any]  # name, roots (project-relative), ref
    order: int
    after: dict[str, str] = field(default_factory=dict)
    undone: bool = False

    def overlaps(self, writes: list[str]) -> bool:
        return any(_under(a, b) or _under(b, a) for a in self.writes for b in writes)


def _under(path: str, folder: str) -> bool:
    return path == folder or folder in ("", ".") or path.startswith(folder.rstrip("/") + "/")


class History:
    def __init__(self, project: Path) -> None:
        self.project = project.resolve()
        self.path = self.project / STATE_DIR / "delegations.json"
        self._lock = threading.Lock()
        data = json.loads(self.path.read_text()) if self.path.exists() else {}
        self.count: int = int(data.get("count", 0))
        self.items: dict[str, Past] = {p["id"]: Past(**p) for p in data.get("delegations", [])}

    def next_number(self) -> int:
        with self._lock:
            self.count += 1
            self._save()
            return self.count

    def next_order(self) -> int:
        return max((p.order for p in self.items.values()), default=0) + 1

    def add(self, past: Past) -> None:
        with self._lock:
            self.items[past.id] = past
            self._save()

    def rel(self, path: Path) -> str:
        return path.resolve().relative_to(self.project).as_posix() if path.resolve() != self.project else "."

    def checkpoint(self, past: Past) -> Checkpoint:
        cp = past.checkpoint
        return Checkpoint(cp["name"], tuple(self.project / r for r in cp["roots"]), cp["ref"])

    def undo(
        self, checkpoints: Checkpoints, did: str, force: bool, running: dict[str, list[str]]
    ) -> tuple[int, int]:
        """Restore a finished delegation's write scope from its checkpoint, by the rules above. `running`:
        the delegations running now and where they write. Returns (files restored, files removed)."""
        past = self.items.get(did)
        if past is None:
            raise UndoError(f"no finished delegation {did!r} with a checkpoint")
        if past.undone:
            raise UndoError(f"{did} is already undone")
        busy = sorted(i for i, writes in running.items() if past.overlaps(writes))
        if busy:
            raise UndoError(f"{', '.join(busy)} is writing in the same place: wait for it, or cancel it")
        later = sorted(
            (
                o
                for o in self.items.values()
                if o.order > past.order and not o.undone and o.overlaps(past.writes)
            ),
            key=lambda o: -o.order,
        )
        if later:
            raise UndoError(f"{', '.join(o.id for o in later)} changed the same place later: undo it first")
        cp = self.checkpoint(past)
        now = checkpoints.fingerprint(cp)
        changed = sorted(k for k in set(now) | set(past.after) if now.get(k) != past.after.get(k))
        if changed and not force:
            raise UndoError(
                f"changed since {did} ended: {', '.join(changed[:5])}{' ...' if len(changed) > 5 else ''}; "
                "undo would throw that away too. Ask the user, then force it to undo anyway"
            )
        restored, removed = checkpoints.restore(cp)
        with self._lock:
            past.undone = True
            self._save()
        return restored, removed

    def _save(self) -> None:
        data = {"count": self.count, "delegations": [asdict(p) for p in self.items.values()]}
        write_private(self.path, json.dumps(data, indent=1))
