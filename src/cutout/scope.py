"""A delegation's scope: what its delegate may touch (R2.8). So far: writable and read-only paths."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from pydantic import BaseModel, ConfigDict, Field

from cutout.config import FILE_NAME, STATE_DIR

if TYPE_CHECKING:
    from cutout.prompts import Prompts


class Scope(BaseModel):
    """The scope from the driver model: paths relative to the project; a folder covers its contents."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    write: list[str] = Field(default_factory=list, description="Paths the delegate may read and write")
    read: list[str] = Field(default_factory=list, description="Paths the delegate may only read")
    commands: list[str] = Field(
        default_factory=list,
        description="Commands it may run, as patterns (`*` matches anything): 'pytest *'",
    )
    network: bool = Field(default=False, description="Whether its commands may use the network")
    tools: list[str] = Field(
        default_factory=list, description="The driver's MCP tools it may use, as patterns: 'search_*'"
    )


class ScopeError(ValueError):
    pass


def inside(root: Path, raw: str) -> Path:
    """`raw` resolved against the project root (symlinks followed); refused if it leads outside."""
    path = (root / raw).resolve()
    if not path.is_relative_to(root):
        raise ScopeError(f"{raw} is outside the project")
    return path


@dataclass(frozen=True)
class ResolvedScope:
    """A scope resolved against the project folder, with symlinks followed."""

    root: Path
    scope: Scope
    write: tuple[Path, ...]
    read: tuple[Path, ...]

    @classmethod
    def of(cls, root: Path, scope: Scope) -> ResolvedScope:
        root = root.resolve()

        def resolve(raw: str) -> Path:
            try:
                return inside(root, raw)
            except ScopeError:
                raise ScopeError(f"scope path {raw!r} is outside the project") from None

        return cls(root, scope, tuple(map(resolve, scope.write)), tuple(map(resolve, scope.read)))

    def path(self, raw: str) -> Path:
        """Where a delegate's path points: relative to the project, symlinks followed."""
        return (self.root / raw).resolve()

    def cutout_own(self, path: Path) -> bool:
        """Cutout's own config and state: never served, whatever the scope says (architecture §6)."""
        return path == self.root / FILE_NAME or path.is_relative_to(self.root / STATE_DIR)

    def can_write(self, path: Path) -> bool:
        return not self.cutout_own(path) and any(path.is_relative_to(p) for p in self.write)

    def can_read(self, path: Path) -> bool:
        return not self.cutout_own(path) and any(path.is_relative_to(p) for p in self.write + self.read)

    def show(self, path: Path) -> str:
        return str(path.relative_to(self.root)) if path.is_relative_to(self.root) else str(path)

    def preamble(self, texts: Prompts) -> str:
        """The boundary preamble: the delegate's scope, stated before its brief (R2.8b)."""
        write = ", ".join(self.scope.write) or "nothing"
        read = ", ".join(self.scope.read) or "nothing else"
        return texts.text("delegate-preamble.md", write=write, read=read)
