"""The quote check: no passage of a `sensitive` or `secret` file crosses in the driver's own words.

The detectors find values (names, numbers, keys); they can't tell that a line of a medical note, a court
record or a diary is private. Whatever the file holds, a passage copied from it is caught here: a run of
`RUN` words in the file's order, or a whole line of at least `LINE_WORDS` words. Words are compared in
lower case, ignoring punctuation and spacing. Values the stand-ins replace (names, amounts, keys) are left
out on both sides: they never cross as they are, so only the words around them can make a quote. The index
of each protected file is kept until the file, or the set of known values, changes.
"""

from __future__ import annotations

import re
import threading
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from pathlib import Path

from cutout.classes import MAX_BYTES, SensitivityMap, walk

RUN = 6  # this many words in a row, copied from a protected file, are a quote
LINE_WORDS = 4  # a whole line of a protected file with at least this many words is one too
PASSAGE_CHARS = 120  # of the file's line, shown to the driver (it is local)
WORD = re.compile(r"\w+")

Gram = tuple[str, ...]


@dataclass(frozen=True)
class Quote:
    file: str  # project-relative
    cls: str
    line: int
    passage: str  # that line of the file, as the driver can find it

    def refusal(self, what: str) -> str:
        """The driver's instructions: what was quoted, and what to do instead."""
        return (
            f"the {what} quotes {self.file} line {self.line} ({self.passage!r}), a {self.cls} file: "
            "its content stays on this machine. Don't copy from it: describe what it holds in your own "
            "words (the kind of document, its layout, the properties that matter), or make up an example "
            "of the same shape with invented content. If the user wants this passage sent as it is, they "
            "can lower the file's class."
        )


@dataclass
class _Index:
    stamp: tuple[int, int, int]  # mtime_ns, size, known values
    cls: str
    lines: list[str]
    runs: dict[Gram, int]  # RUN words in a row -> the line (1-based) where they start
    whole: dict[Gram, int]  # lines shorter than RUN words (at least LINE_WORDS) -> their line


class QuoteCheck:
    def __init__(self, project: Path, smap: SensitivityMap, known: Callable[[], Iterable[str]]) -> None:
        self.project = project
        self.smap = smap
        self.known = known  # the real values that have stand-ins
        self._lock = threading.Lock()
        self._files: dict[str, _Index] = {}
        self._values: tuple[int, re.Pattern[str] | None] = (0, None)

    def find(self, text: str, allowed: Callable[[str], bool] = lambda _rel: False) -> Quote | None:
        """The first passage of a protected file in `text`, if any. `allowed(rel)`: a file the user let this
        delegation read, so its passages may be in what it sees."""
        with self._lock:
            values = self._known()
            pieces = _pieces(text, values)
            grams = {n: {g for piece in pieces for g in _grams(piece, n)} for n in range(LINE_WORDS, RUN + 1)}
            if not grams[LINE_WORDS]:
                return None
            indexes = self._protected(allowed, values)
        for rel, index in indexes:
            hits = [index.runs[g] for g in grams[RUN] if g in index.runs]
            hits += [index.whole[g] for n in range(LINE_WORDS, RUN) for g in grams[n] if g in index.whole]
            if hits:
                return self._quote(rel, index, min(hits))
        return None

    def _known(self) -> re.Pattern[str] | None:
        """One pattern for every known value, longest first; rebuilt when values are added."""
        values = sorted(set(self.known()), key=len, reverse=True)
        if len(values) != self._values[0]:
            pattern = re.compile("|".join(map(re.escape, values))) if values else None
            self._values = (len(values), pattern)
        return self._values[1]

    def _protected(
        self, allowed: Callable[[str], bool], values: re.Pattern[str] | None
    ) -> list[tuple[str, _Index]]:
        """The index of every protected text file, brought up to date (those `allowed` are left out)."""
        found = []
        seen = set()
        for path in walk(self.project, self.project):
            rel = path.relative_to(self.project).as_posix()
            cls = self.smap.class_of(rel)[0]
            if cls == "normal":
                continue
            seen.add(rel)
            if allowed(rel):
                continue
            try:
                st = path.stat()
            except OSError:
                continue
            stamp = (st.st_mtime_ns, st.st_size, self._values[0])
            index = self._files.get(rel)
            if index is None or index.stamp != stamp or index.cls != cls:
                index = _index(path, stamp, cls, values)
                if index is None:
                    continue
                self._files[rel] = index
            found.append((rel, index))
        for rel in set(self._files) - seen:
            del self._files[rel]
        return found

    @staticmethod
    def _quote(rel: str, index: _Index, line: int) -> Quote:
        passage = index.lines[line - 1].strip()
        if len(passage) > PASSAGE_CHARS:
            passage = passage[:PASSAGE_CHARS] + "…"
        return Quote(rel, index.cls, line, passage)


def _index(
    path: Path, stamp: tuple[int, int, int], cls: str, values: re.Pattern[str] | None
) -> _Index | None:
    if stamp[1] > MAX_BYTES:
        return None
    try:
        raw = path.read_bytes()
    except OSError:
        return None
    if b"\x00" in raw[:8192]:  # not text
        return None
    lines = raw.decode(errors="replace").splitlines()
    stream: list[tuple[str | None, int]] = []  # each word with its line; None where a known value was
    whole: dict[Gram, int] = {}
    for number, line in enumerate(lines, 1):
        pieces = _pieces(line, values)
        for i, piece in enumerate(pieces):
            stream += [(None, number)] * (i > 0) + [(w, number) for w in piece]
        if len(pieces) == 1 and LINE_WORDS <= len(pieces[0]) < RUN:
            whole.setdefault(tuple(pieces[0]), number)
    runs: dict[Gram, int] = {}
    for i in range(len(stream) - RUN + 1):
        window = [w for w, _ in stream[i : i + RUN]]
        if None not in window:
            runs.setdefault(tuple(w for w in window if w is not None), stream[i][1])
    return _Index(stamp, cls, lines, runs, whole)


def _pieces(text: str, values: re.Pattern[str] | None) -> list[list[str]]:
    """The words of `text` in lower case, split where a known value is (a run never spans one)."""
    parts = values.split(text) if values is not None else [text]
    return [[w.lower() for w in WORD.findall(part)] for part in parts]


def _grams(words: list[str], n: int) -> list[Gram]:
    return [tuple(words[i : i + n]) for i in range(len(words) - n + 1)]
