"""Cloud-built tools (R2.10): a tool a delegate wrote for the local side, kept per project in `.cutout/tools/`
and run offline on private data. Sharing one with all projects (`$XDG_DATA_HOME/cutout/tools/`) takes the
user, after they've seen its scan.
"""

from __future__ import annotations

import json
import os
import shutil
from dataclasses import dataclass
from pathlib import Path

from cutout.config import STATE_DIR
from cutout.scan import scan

RUNNERS = {".py": ["python3"], ".sh": ["sh"]}


class ToolError(ValueError):
    pass


@dataclass(frozen=True)
class Tool:
    name: str
    file: Path  # inside the store
    flags: list[str]  # its scan

    def argv(self, args: list[str]) -> list[str]:
        return [*RUNNERS.get(self.file.suffix, []), str(self.file), *args]


def shared_dir() -> Path:
    base = os.environ.get("XDG_DATA_HOME") or str(Path.home() / ".local" / "share")
    return Path(base) / "cutout" / "tools"


class Tools:
    def __init__(self, project: Path) -> None:
        self.project = project
        self.local = project / STATE_DIR / "tools"

    def resolve(self, tool: str, known: dict[str, str]) -> Tool:
        """A project file (kept in the project's store, scanned) or the name of a kept or shared tool."""
        path = (self.project / tool).resolve()
        if (
            path.is_file()
            and path.is_relative_to(self.project)
            and not path.is_relative_to(self.local.parent)
        ):
            return self._keep(path, known)
        for base in (self.local, shared_dir()):
            meta = base / tool / "tool.json"
            if meta.is_file():
                data = json.loads(meta.read_text())
                return Tool(tool, base / tool / data["file"], data["scan"])
        raise ToolError(f"there's no tool {tool!r}: name a project file, or a tool kept before")

    def share_text(self, name: str) -> str:
        tool = self._kept(name)
        scanned = "; ".join(tool.flags) if tool.flags else "nothing flagged"
        return (
            f"Share the cloud-built tool {name!r} with all your projects? Its scan: {scanned}. It always "
            "runs "
            "with no network, reading only the paths named; shared, it can be run in any project."
        )

    def share(self, name: str) -> None:
        tool = self._kept(name)
        target = shared_dir() / name
        if target.exists():
            shutil.rmtree(target)
        shutil.copytree(tool.file.parent, target)

    def _kept(self, name: str) -> Tool:
        meta = self.local / name / "tool.json"
        if not meta.is_file():
            raise ToolError(f"there's no tool {name!r} kept in this project")
        data = json.loads(meta.read_text())
        return Tool(name, self.local / name / data["file"], data["scan"])

    def _keep(self, path: Path, known: dict[str, str]) -> Tool:
        name = path.stem
        store = self.local / name
        store.mkdir(parents=True, exist_ok=True)
        target = store / path.name
        shutil.copy2(path, target)
        text = path.read_text(errors="replace")
        flags = scan([(path.relative_to(self.project).as_posix(), "", text)], known)
        source = path.relative_to(self.project).as_posix()
        (store / "tool.json").write_text(json.dumps({"file": path.name, "source": source, "scan": flags}))
        return Tool(name, target, flags)
