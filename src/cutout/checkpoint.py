"""Checkpoints of a delegation's write scope, and undo (R6.7; architecture §3.3, D16).

Writes are possible only inside the write scope (R2.8), plus paths the user let a delegate write, so a copy of
those is enough to undo a delegation as a whole. In a git repo the copy is a commit on a private ref,
`refs/cutout/checkpoints/<name>`, built through a temporary index, so the user's index, branches and HEAD are
never touched; files git ignores and `secret` files go to the copy store instead, so no git object holds them.
Outside git it's all a file copy under `.cutout/checkpoints/<name>/`. A manifest keeps exact modes, symlinks
and folders. Cutout's own files are never part of a checkpoint, and undo never touches them.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import stat
import subprocess
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from cutout.config import FILE_NAME, STATE_DIR

GIT_TIMEOUT = 120.0
IDENTITY = {
    "GIT_AUTHOR_NAME": "Cutout",
    "GIT_AUTHOR_EMAIL": "cutout@localhost",
    "GIT_COMMITTER_NAME": "Cutout",
    "GIT_COMMITTER_EMAIL": "cutout@localhost",
}


class CheckpointError(RuntimeError):
    pass


@dataclass(frozen=True)
class Checkpoint:
    name: str
    roots: tuple[Path, ...]  # the write scope
    ref: str | None  # git mode: the private ref; copy mode: None


class Checkpoints:
    def __init__(self, project: Path) -> None:
        self.root = project.resolve()
        self.state = self.root / STATE_DIR
        self.repo = self._repo_root()

    def take(self, label: str, roots: tuple[Path, ...], private: Callable[[Path], bool]) -> Checkpoint:
        """Checkpoint the write scope. In git mode, files git ignores or `private` marks (secret ones) go to
        the copy store under `.cutout/`, never into git objects, which a push could publish."""
        name = f"{datetime.now(UTC).strftime('%Y%m%dT%H%M%S%f')}-{label}"
        files, dirs = self._entries(roots)
        store = self.state / "checkpoints" / name
        store.mkdir(parents=True, exist_ok=True)
        ref, copied = None, files
        if self.repo is not None:
            ignored = self._ignored(files)
            in_git = [f for f in files if f not in ignored and not private(f)]
            try:
                ref = self._git_take(name, label, in_git)
                copied = [f for f in files if f not in set(in_git)]
            except CheckpointError:
                ref, copied = None, files  # e.g. a nested repository in the scope: copy everything
        for f in copied:
            self._copy(f, store / f.relative_to(self.root))
        manifest = {
            "files": {self._rel(f): stat.S_IMODE(f.lstat().st_mode) for f in files if not f.is_symlink()},
            "links": [self._rel(f) for f in files if f.is_symlink()],
            "dirs": [self._rel(d) for d in dirs],
            "copied": [self._rel(f) for f in copied],
            "extra": {},
        }
        self._manifest_path(name).write_text(json.dumps(manifest))
        return Checkpoint(name, roots, ref)

    def extend(self, cp: Checkpoint, path: Path) -> None:
        """Add a file outside the write scope that the user let the delegate write: undo covers it too."""
        manifest = json.loads(self._manifest_path(cp.name).read_text())
        rel = self._rel(path)
        if rel in manifest["extra"] or any(path.is_relative_to(r) for r in cp.roots):
            return
        existed = path.is_symlink() or path.exists()
        if existed:
            self._copy(path, self.state / "checkpoints" / cp.name / "extra" / rel)
        manifest["extra"][rel] = (
            stat.S_IMODE(path.lstat().st_mode)
            if existed and not path.is_symlink()
            else (-1 if existed else None)
        )
        self._manifest_path(cp.name).write_text(json.dumps(manifest))

    def fingerprint(self, cp: Checkpoint) -> dict[str, str]:
        """What the scope (and approved extra paths) hold now: to tell later changes from the delegation's."""
        manifest = json.loads(self._manifest_path(cp.name).read_text())
        files, _ = self._entries(cp.roots)
        files += [
            self.root / r
            for r in manifest["extra"]
            if (self.root / r).is_symlink() or (self.root / r).exists()
        ]
        prints = {}
        for f in files:
            if f.is_symlink():
                prints[self._rel(f)] = "link:" + os.readlink(f)
            elif f.is_file():
                digest = hashlib.sha256(f.read_bytes()).hexdigest()
                prints[self._rel(f)] = f"{stat.S_IMODE(f.stat().st_mode):o}:{digest}"
        return prints

    def changes(self, cp: Checkpoint, limit: int = 1_000_000) -> list[tuple[str, str | None, str | None]]:
        """(path, text before, text now) for every file the delegation added, changed or removed in its write
        scope and approved extra paths; None for a side that is binary or very large."""
        manifest = json.loads(self._manifest_path(cp.name).read_text())
        store = self.state / "checkpoints" / cp.name
        files, _ = self._entries(cp.roots)
        now = {self._rel(f) for f in files if not f.is_symlink()}
        extras = set(manifest["extra"])
        found: list[tuple[str, str | None, str | None]] = []
        for rel in sorted(now | set(manifest["files"]) | extras):
            if rel in extras:
                before_path = store / "extra" / rel
                before = _text(before_path, limit) if before_path.is_file() else ""
            elif rel not in manifest["files"]:
                before = ""
            elif rel in manifest["copied"] or cp.ref is None:
                before = _text(store / rel, limit)
            else:
                before = self._git_text(cp.ref, rel, limit)
            current = self.root / rel
            after = _text(current, limit) if current.is_file() and not current.is_symlink() else ""
            if before == after:
                continue
            found.append((rel, before, after))
        return found

    def _git_text(self, ref: str, rel: str, limit: int) -> str | None:
        assert self.repo is not None
        repo_rel = (self.root / rel).relative_to(self.repo).as_posix()
        try:
            out = self._git(["cat-file", "blob", f"{ref}:{repo_rel}"], {})
        except CheckpointError:
            return ""
        return out if len(out) <= limit and "\0" not in out[:8192] else None

    def restore(self, cp: Checkpoint) -> tuple[int, int]:
        """Put the write scope (and approved extra paths) back exactly as they were. Returns (files restored,
        files removed)."""
        store = self.state / "checkpoints" / cp.name
        manifest = json.loads(self._manifest_path(cp.name).read_text())
        saved = {self.root / r for r in [*manifest["files"], *manifest["links"]]}
        files, dirs = self._entries(cp.roots)
        removed = [f for f in files if f not in saved]
        for f in removed:
            f.unlink(missing_ok=True)
        for f in saved:  # clear the way, also where a file became a folder
            if f.is_dir() and not f.is_symlink():
                shutil.rmtree(f)
            elif f.is_symlink() or f.exists():
                f.unlink()
        if cp.ref is not None:
            with self._index(cp.name + "-undo") as env:
                self._git(["read-tree", cp.ref], env)
                self._git(["checkout-index", "--all", "--force"], env)
        for rel in manifest["copied"]:
            self._copy(store / rel, self.root / rel)
        for rel, mode in manifest["files"].items():
            (self.root / rel).chmod(mode)
        kept = {self.root / d for d in manifest["dirs"]}
        for d in sorted(dirs, key=lambda p: len(p.parts), reverse=True):  # folders the delegate made
            if d not in kept and d.is_dir() and not any(d.iterdir()):
                d.rmdir()
        for d in kept:
            d.mkdir(parents=True, exist_ok=True)
        for rel, mode in manifest["extra"].items():
            target = self.root / rel
            if target.is_dir() and not target.is_symlink():
                shutil.rmtree(target)
            else:
                target.unlink(missing_ok=True)
            if mode is not None:
                self._copy(store / "extra" / rel, target)
                if mode >= 0:
                    target.chmod(mode)
        return len(saved) + len(manifest["extra"]), len(removed)

    # ------------------------------------------------------------ helpers
    def _git_take(self, name: str, label: str, files: list[Path]) -> str:
        assert self.repo is not None
        ref = f"refs/cutout/checkpoints/{name}"
        with self._index(name) as env:
            rels = [str(f.relative_to(self.repo)) for f in files]
            for start in range(0, len(rels), 500):  # keep each command line short
                self._git(["add", "--force", "--", *rels[start : start + 500]], env)
            tree = self._git(["write-tree"], env).strip()
            message = f"cutout checkpoint {label}"
            commit = self._git(["commit-tree", tree, "-m", message], {**env, **IDENTITY}).strip()
            self._git(["update-ref", ref, commit], env)
        return ref

    def _entries(self, roots: tuple[Path, ...]) -> tuple[list[Path], list[Path]]:
        """Files and symlinks (to anything: never followed), and real folders, in the write scope. Cutout's
        own files and `.git` are left out."""
        files: set[Path] = set()
        dirs: set[Path] = set()
        for root in roots:
            if root.is_symlink() or root.is_file():
                files.add(root)
            elif root.is_dir():
                for dirpath, dirnames, filenames in os.walk(root):
                    here = Path(dirpath)
                    dirs.add(here)
                    links = [d for d in dirnames if (here / d).is_symlink()]
                    files |= {here / d for d in links}
                    dirnames[:] = [d for d in dirnames if d not in (".git", STATE_DIR) and d not in links]
                    files |= {here / n for n in filenames}
        return sorted(f for f in files if not self._own(f)), sorted(d for d in dirs if not self._own(d))

    def _rel(self, path: Path) -> str:
        return path.relative_to(self.root).as_posix()

    def _manifest_path(self, name: str) -> Path:
        return self.state / "checkpoints" / f"{name}.json"

    @staticmethod
    def _copy(source: Path, target: Path) -> None:
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, target, follow_symlinks=False)

    def _ignored(self, files: list[Path]) -> set[Path]:
        """The files git ignores (check-ignore exits 1 when none are)."""
        assert self.repo is not None
        if not files:
            return set()
        paths = "\0".join(str(f.relative_to(self.repo)) for f in files) + "\0"
        try:
            out = subprocess.run(
                ["git", "check-ignore", "--stdin", "-z"],
                cwd=self.repo,
                input=paths,
                capture_output=True,
                text=True,
                timeout=GIT_TIMEOUT,
                check=False,
            )
        except subprocess.TimeoutExpired:
            raise CheckpointError("git check-ignore timed out") from None
        if out.returncode not in (0, 1):
            raise CheckpointError(f"git check-ignore failed: {out.stderr.strip()[:300]}")
        return {self.repo / p for p in out.stdout.split("\0") if p}

    def _own(self, path: Path) -> bool:
        return path == self.root / FILE_NAME or path.is_relative_to(self.state) or ".git" in path.parts

    def _repo_root(self) -> Path | None:
        try:
            out = subprocess.run(
                ["git", "rev-parse", "--show-toplevel"],
                cwd=self.root,
                capture_output=True,
                text=True,
                timeout=GIT_TIMEOUT,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            return None
        return Path(out.stdout.strip()).resolve() if out.returncode == 0 and out.stdout.strip() else None

    def _index(self, name: str) -> _TempIndex:
        return _TempIndex(self.state / "tmp" / f"index-{name}")

    def _git(self, args: list[str], env: dict[str, str]) -> str:
        assert self.repo is not None
        try:
            out = subprocess.run(
                ["git", *args],
                cwd=self.repo,
                env={**os.environ, **env},
                capture_output=True,
                text=True,
                timeout=GIT_TIMEOUT,
                check=False,
            )
        except subprocess.TimeoutExpired:
            raise CheckpointError(f"git {args[0]} timed out") from None
        if out.returncode != 0:
            raise CheckpointError(f"git {args[0]} failed: {out.stderr.strip()[:300]}")
        return out.stdout


class _TempIndex:
    """A private git index file (GIT_INDEX_FILE), removed afterwards: the user's index stays untouched."""

    def __init__(self, path: Path) -> None:
        self.path = path

    def __enter__(self) -> dict[str, str]:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.unlink(missing_ok=True)
        return {"GIT_INDEX_FILE": str(self.path)}

    def __exit__(self, *exc: object) -> None:
        self.path.unlink(missing_ok=True)


def _text(path: Path, limit: int) -> str | None:
    """A file's text, or None when it's binary or over `limit` bytes (not scanned)."""
    try:
        if path.stat().st_size > limit:
            return None
        raw = path.read_bytes()
    except OSError:
        return ""
    if b"\0" in raw[:8192]:
        return None
    return raw.decode("utf-8", errors="replace")
