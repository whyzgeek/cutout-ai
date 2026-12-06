"""The sensitivity map: which content is in which class (R3.9, R3.10; architecture §4.1).

The map stores facts, `.cutout/map.json`: what the detectors found in each file (entity types and counts,
never the values) and the driver model's raises. A file's class is worked out from those facts and the
current config each time, so a config edit applies at once:

1. `cutout.toml` and `.cutout/` are always `secret`.
2. Automatic classes: the built-in secret path rules, detector findings (any finding makes a file
   `sensitive`), files that can't be scanned (`sensitive`), and the project default class.
3. The user's `[rules] normal` lowers those automatic classes; only the user config can.
4. The stricter of that, the config's `secret` and `sensitive` rules and the driver model's raises wins.
"""

from __future__ import annotations

import fnmatch
import json
import os
import re
import threading
from collections import Counter, defaultdict
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath
from typing import Any, Literal

from cutout import detect
from cutout.config import FILE_NAME, STATE_DIR, Config, ConfigError
from cutout.requests import text_mismatch
from cutout.scope import inside

Class = Literal["normal", "sensitive", "secret"]
RANK: dict[Class, int] = {"normal": 0, "sensitive": 1, "secret": 2}

HARD_SECRET = (FILE_NAME, f"{STATE_DIR}/")
BUILTIN_SECRET = (
    ".env",
    ".env.*",
    "*.pem",
    "*.key",
    "*.p12",
    "*.pfx",
    "*.jks",
    "*.keystore",
    "*.kdbx",
    "id_rsa",
    "id_dsa",
    "id_ecdsa",
    "id_ed25519",
    ".netrc",
    ".pgpass",
    ".pypirc",
    ".npmrc",
    ".git-credentials",
    ".git/",
    ".ssh/",
    ".gnupg/",
    ".aws/credentials",
    "*.tfstate",
)
SKIP_DIRS = {".git", STATE_DIR, ".venv", "venv", "node_modules", "__pycache__", ".mypy_cache", ".ruff_cache"}
MAX_BYTES = 1_000_000
LIST_MAX = 15  # entries per class in a summary before they're grouped by folder
MAP_FILE = "map.json"


OnFound = Callable[[str, list[detect.Finding]], None] | None


class MapError(ValueError):
    """A request the map refuses; the message says why, for the driver model."""


def matches(rel: str, pattern: str, anywhere: bool = False) -> bool:
    """Whether a project-relative path matches a rule, folder by folder (`*` stays within one name):
    - without `/` (`.env`, `*.pem`), the pattern matches any file or folder name on the path;
    - with `/` (`src/*.py`, `data/`), it matches from the project root, or at any depth with `anywhere`;
    - `**` matches any number of folders; a match on a folder covers everything in it;
    - a trailing `/` matches folders only."""
    parts = PurePosixPath(rel).parts
    pat = tuple(pattern.strip("/").split("/"))
    if len(pat) == 1 or anywhere:
        pat = ("**", *pat)
    ends = range(1, len(parts)) if pattern.endswith("/") else range(1, len(parts) + 1)
    return any(_match_parts(parts[:end], pat) for end in ends)


def _match_parts(parts: tuple[str, ...], pat: tuple[str, ...]) -> bool:
    if not pat:
        return not parts
    if pat[0] == "**":
        return any(_match_parts(parts[i:], pat[1:]) for i in range(len(parts) + 1))
    return bool(parts) and fnmatch.fnmatchcase(parts[0], pat[0]) and _match_parts(parts[1:], pat[1:])


class SensitivityMap:
    def __init__(self, cfg: Config, project: Path) -> None:
        self.cfg = cfg
        self.root = project.resolve()
        self.path = self.root / STATE_DIR / MAP_FILE
        self._lock = threading.Lock()
        self._detectors: Sequence[detect.Detector] | None = None
        try:
            data = json.loads(self.path.read_text()) if self.path.exists() else {}
        except (OSError, ValueError) as e:
            raise ConfigError(
                f"{self.path}: the sensitivity map is unreadable ({e}); delete it to start over"
            ) from None
        self.files: dict[str, dict[str, Any]] = data.get("files", {})
        self.raised: dict[str, Class] = data.get("raised", {})
        self.reviewed: bool = data.get("reviewed", False)
        self.labels: list[str] = data.get("detectors", [])
        self.lowered: dict[str, Class] = data.get("lowered", {})  # the user's "always" answers
        self.on_found: OnFound = None  # set by the mapping store: it learns every value the detectors find
        self.review: tuple[str, str] | None = None  # (request id, text) awaiting the user's validation
        self.lowering: dict[str, tuple[list[str], str]] = {}  # request id -> (keys, text)
        self._reviews = 0
        self._lowerings = 0

    # ------------------------------------------------------------ classes
    def class_of(self, rel: str) -> tuple[Class, str]:
        """A project-relative file's class and the reason for it (thread-safe)."""
        with self._lock:
            return self._class_of(rel)

    def _class_of(self, rel: str, follow: bool = True) -> tuple[Class, str]:
        """A project-relative file's class and the reason for it. A symlink is at least as strict as the
        file it points to."""
        if any(matches(rel, p) for p in HARD_SECRET):
            return "secret", "Cutout's own config or state"
        facts = self.files.get(rel, {})
        auto: list[tuple[Class, str]] = [(self.cfg.project.default_class, "project default class")]
        auto += [
            ("secret", f"secret path rule {p}") for p in BUILTIN_SECRET if matches(rel, p, anywhere=True)
        ]
        if facts.get("unscanned"):
            auto.append(("sensitive", f"not scanned ({facts['unscanned']})"))
        if facts.get("found"):
            found = ", ".join(f"{k} x{n}" if n > 1 else k for k, n in sorted(facts["found"].items()))
            auto.append(("sensitive", f"found {found}"))
        lowered = next((p for p in self.cfg.rules.normal if matches(rel, p)), None)
        candidates: list[tuple[Class, str]] = [_strictest(auto)]
        if lowered is not None:
            candidates = [("normal", f"lowered by rule normal {lowered}")]
        elif any(_covers(key, rel) for key in self.lowered):
            candidates = [("normal", 'lowered by the user\'s "always" answer')]
        rules = self.cfg.rules
        candidates += [("secret", f"config rule secret {p}") for p in rules.secret if matches(rel, p)]
        candidates += [
            ("sensitive", f"config rule sensitive {p}") for p in rules.sensitive if matches(rel, p)
        ]
        candidates += [
            (c, "raised by the driver model") for key, c in self.raised.items() if _covers(key, rel)
        ]
        if follow and facts.get("link"):
            target, why = self._class_of(facts["link"], follow=False)
            candidates.append((target, f"links to {facts['link']}: {why}"))
        return _strictest(candidates)

    def classify(self, paths: list[str], cls: Class) -> dict[str, Any]:
        """Raise classes (the driver model's judgement). Lowering is refused: only the user can lower."""
        keys = [self._key(p) for p in paths]
        with self._lock:
            return self._classify(paths, keys, cls)

    def _classify(self, paths: list[str], keys: list[str], cls: Class) -> dict[str, Any]:
        lower: list[tuple[str, str, str]] = []  # (given, key, why): sensitive -> normal, the user decides
        for given, key in zip(paths, keys, strict=True):
            if not key.endswith("/"):
                current, why = self._class_of(key)
                if cls == "normal" and current == "sensitive":
                    if why.startswith("config rule") or why == "raised by the driver model":
                        raise MapError(
                            f"{given} is sensitive by {why}; lowering it takes the user editing their config"
                        )
                    lower.append((given, key, why))
                elif RANK[cls] < RANK[current]:
                    raise MapError(
                        f"{given} is {current}; only the user can lower a class: a secret through "
                        "`[rules] normal = [...]` in their cutout.toml, a sensitive one by answering "
                        '"always" to a request'
                    )
        if lower:
            return self._lowering_request(lower)
        for key in keys:
            if RANK[cls] > RANK[self.raised.get(key, "normal")]:
                self.raised[key] = cls
            base = self.root / key
            if cls != "normal" and self.on_found is not None:  # its figures get stand-ins from now on
                for f in [base] if base.is_file() else walk(base, self.root):
                    _learn_amounts(f, self.on_found)
        self._save()
        return {given: cls for given in paths}

    def _lowering_request(self, lower: list[tuple[str, str, str]]) -> dict[str, Any]:
        """Lowering `sensitive` to `normal` is the user's call, by an "always" answer (R3.10)."""
        names = ", ".join(given for given, _, _ in lower)
        whys = "; ".join(why for _, _, why in lower)
        text = (
            f"Lower {names} from sensitive to normal: from now on its real content crosses to cloud "
            f'delegates as it is ({whys}). Only an "always" answer does this.'
        )
        self._lowerings += 1
        request_id = f"l{self._lowerings}"
        self.lowering[request_id] = ([key for _, key, _ in lower], text)
        return {"request": request_id, "text": text, "choices": ["always"]}

    def approve_lowering(self, request_id: str, choice: str, text: str) -> None:
        with self._lock:
            pending = self.lowering.get(request_id)
            if pending is None:
                raise MapError(f"there is no pending request {request_id!r}")
            if why := text_mismatch(request_id, text, pending[1]):
                raise MapError(why)
            if choice != "always":
                raise MapError('only an "always" answer lowers a class')
            for key in pending[0]:
                self.lowered[key] = "normal"
            del self.lowering[request_id]
            self._save()

    # ------------------------------------------------------------ assess
    def assess(self, paths: list[str]) -> dict[str, Any]:
        """Run the detectors over these paths, record what they found, and summarise the classes."""
        with self._lock:
            detectors = self._detectors_now()
            seen: list[str] = []
            for raw in paths:
                key = self._key(raw)
                base = self.root / key
                files = [base] if base.is_file() else walk(base, self.root)
                if base.is_dir():  # forget files that are gone
                    here = {self._rel(f) for f in files}
                    for stale in [r for r in self.files if _covers(key, r) and r not in here]:
                        del self.files[stale]
                for f in files:
                    rel = self._rel(f)
                    self.files[rel] = _scan(f, detectors, self.root, self.on_found)
                    seen.append(rel)
                    if self.on_found is not None and self._class_of(rel)[0] != "normal":
                        _learn_amounts(f, self.on_found)  # a payslip's figures are personal data too
            self.labels = [d.label for d in detectors]
            self.reviewed = False
            self._save()
            return self._summary(sorted(set(seen)))

    def detectors(self) -> Sequence[detect.Detector]:
        with self._lock:
            return self._detectors_now()

    def _detectors_now(self) -> Sequence[detect.Detector]:
        if self._detectors is None:
            try:
                self._detectors = detect.build(self.cfg.detectors, self.root / STATE_DIR / "tmp")
            except detect.DetectorUnavailable as e:
                raise MapError(str(e)) from None
        return self._detectors

    def _summary(self, rels: list[str]) -> dict[str, Any]:
        by_class: dict[Class, list[tuple[str, str]]] = defaultdict(list)
        for rel in rels:
            cls, why = self._class_of(rel)
            by_class[cls].append((rel, why))
        counts = {c: len(by_class[c]) for c in ("secret", "sensitive", "normal")}
        secret, sensitive = _entries(by_class["secret"]), _entries(by_class["sensitive"])
        self._reviews += 1
        lines = ["Sensitivity map to validate:"]
        lines += [f"secret: {name} ({why})" for name, why in secret]
        lines += [f"sensitive: {name} ({why})" for name, why in sensitive]
        lines += [f"normal: {counts['normal']} files", f"Detectors: {', '.join(self.labels) or 'none'}"]
        self.review = (f"m{self._reviews}", "\n".join(lines))
        return {
            "reviewed": self.reviewed,
            "detectors": self.labels,
            "counts": counts,
            "secret": [f"{name}: {why}" for name, why in secret],
            "sensitive": [f"{name}: {why}" for name, why in sensitive],
            "review": {"request": self.review[0], "text": self.review[1]},
            "next": "Raise classes with `classify` if needed (only the user can lower them), then show the "
            "user "
            "the review and pass it to `approve`; nothing is delegated before that.",
        }

    def approve_review(self, request_id: str, text: str) -> None:
        """The user validated the map (R3.6) through the hub-written prompt."""
        with self._lock:
            if self.review is None or request_id != self.review[0]:
                raise MapError(f"there is no pending request {request_id!r}")
            if why := text_mismatch(request_id, text, self.review[1]):
                raise MapError(why)
            self.reviewed, self.review = True, None
            self._save()

    # ------------------------------------------------------------ paths and storage
    def _key(self, raw: str) -> str:
        """A project-relative key; folders end with `/`. Paths outside the project are refused."""
        try:
            path = inside(self.root, raw)
        except ValueError as e:
            raise MapError(str(e)) from None
        rel = path.relative_to(self.root).as_posix()
        if path.is_dir():
            return "./" if rel == "." else f"{rel}/"
        return rel

    def _rel(self, path: Path) -> str:
        return path.relative_to(self.root).as_posix()

    def _save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        data = {
            "assessed": datetime.now(UTC).isoformat(timespec="seconds"),
            "reviewed": self.reviewed,
            "detectors": self.labels,
            "files": self.files,
            "raised": self.raised,
            "lowered": self.lowered,
        }
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, indent=1, sort_keys=True))
        tmp.replace(self.path)


def _strictest(candidates: list[tuple[Class, str]]) -> tuple[Class, str]:
    best = candidates[0]
    for c in candidates[1:]:
        if RANK[c[0]] > RANK[best[0]]:
            best = c
    return best


def _covers(key: str, rel: str) -> bool:
    return key == "./" or rel == key or (key.endswith("/") and rel.startswith(key))


def walk(base: Path, root: Path) -> list[Path]:
    """Files under `base`, skipping tool folders and symlinks that lead out of the project."""
    files = []
    for dirpath, dirnames, filenames in os.walk(base):
        dirnames[:] = sorted(d for d in dirnames if d not in SKIP_DIRS)
        for name in sorted(filenames):
            f = Path(dirpath) / name
            if f.is_file() and f.resolve().is_relative_to(root):
                files.append(f)
    return files


def _scan(path: Path, detectors: Sequence[detect.Detector], root: Path, on_found: OnFound) -> dict[str, Any]:
    """What the detectors found in one file: entity types and counts, never the values (those go to
    `on_found`, the mapping store)."""
    if any(matches(path.name, p) for p in HARD_SECRET):
        return {}
    if path.is_symlink():  # walk keeps only links that stay in the project
        return {"link": path.resolve().relative_to(root).as_posix()}
    try:
        if path.stat().st_size > MAX_BYTES:
            return {"unscanned": "over 1 MB"}
        raw = path.read_bytes()
    except OSError:
        return {"unscanned": "unreadable"}
    if b"\0" in raw[:8192]:
        return {"unscanned": "binary"}
    text = raw.decode("utf-8", errors="replace")
    findings = [f for d in detectors for f in d.scan(path.name, text)]
    if findings and on_found is not None:
        on_found(text, findings)
    found = Counter(f.kind for f in findings)
    return {"found": dict(found)} if found else {}


# Money amounts: with thousands separators (61,240.00 / 61.240,00) or exactly two decimals (389.50).
# Not years, counts or rates written without two decimals.
AMOUNT = re.compile(
    r"(?<![\w.,])(?:\d{1,3}(?:,\d{3})+(?:\.\d{2})?|\d{1,3}(?:\.\d{3})+,\d{2}|\d+[.,]\d{2})(?![\w]|[.,]\d)"
)


def _learn_amounts(path: Path, on_found: Callable[[str, list[detect.Finding]], None]) -> None:
    """The money amounts in a sensitive or secret file: the mapping store gives each a stand-in, so wherever
    one crosses later (a brief that quotes it), a fake of the same layout and size goes instead."""
    try:
        if path.stat().st_size > MAX_BYTES or path.is_symlink():
            return
        text = path.read_text(errors="replace")
    except OSError:
        return
    found = [detect.Finding("AMOUNT", m.start(), m.end()) for m in AMOUNT.finditer(text)]
    if found:
        on_found(text, found)


def _entries(items: list[tuple[str, str]]) -> list[tuple[str, str]]:
    """(path, why); past LIST_MAX, grouped by folder so the summary stays short for a small model."""
    if len(items) <= LIST_MAX:
        return items
    groups: dict[str, list[str]] = defaultdict(list)
    for rel, why in items:
        groups[str(PurePosixPath(rel).parent)].append(why)
    if len(groups) > LIST_MAX:
        top: dict[str, list[str]] = defaultdict(list)
        for folder, whys in groups.items():
            top[PurePosixPath(folder).parts[0] if folder != "." else "."] += whys
        groups = top
    lines: list[tuple[str, str]] = []
    for folder, whys in sorted(groups.items()):
        reasons = sorted(
            {r for w in whys for r in re.sub(r" x\d+", "", w.removeprefix("found ")).split(", ")}
        )
        shown = ", ".join(reasons[:3]) + (", ..." if len(reasons) > 3 else "")
        name = "./" if folder == "." else f"{folder}/"
        lines.append((name, f"{len(whys)} files: {shown}"))
    return lines
