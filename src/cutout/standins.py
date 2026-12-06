"""Stand-ins: what crosses instead of real values (check step 7; architecture §4.3; R5.6, R5.7, R5.9).

Every outgoing text is scanned by the map's detectors, then:
- `sensitive` content (and every brief): each finding is replaced, and so is every real value the mapping
  store already knows; personal data gets a realistic fake in the same format, a secret a placeholder;
- `normal` content: secrets still become placeholders; other findings are flagged, not changed.

Fakes keep the properties a task is likely to depend on, per type: a full name stays a full name (same
number of words), an email keeps its top-level domain, a phone number its country code and layout, an IBAN
its country and a valid checksum, a card number its first digit and a valid Luhn digit, an SSN its layout.

One fake per real value per project, in the mapping store `.cutout/standins.json`. It holds real values, so
it is the most sensitive file Cutout writes: it's never served to a delegate (Cutout's own state), survives
restarts, and goes when the project state is deleted.
"""

from __future__ import annotations

import hashlib
import json
import random
import re
import secrets
import string
import threading
from collections import Counter
from pathlib import Path
from typing import Any

from faker import Faker

from cutout.classes import SensitivityMap
from cutout.config import STATE_DIR, ConfigError
from cutout.detect import Finding
from cutout.private import write_private

STORE_FILE = "standins.json"
Span = tuple[int, int, str]  # start, end, kind
PLACEHOLDER = "CUTOUT_{kind}_{n}"


class StandIns:
    def __init__(self, project: Path, smap: SensitivityMap) -> None:
        self.path = project / STATE_DIR / STORE_FILE
        self.smap = smap
        smap.on_found = self.learn  # values found while assessing are replaced wherever they cross later
        self._lock = threading.Lock()
        self._sent: dict[str, list[str]] | None = None  # stand-ins of the crossing being rewritten
        self._nearby: set[str] = set()  # parts of the real values in the text being rewritten
        try:
            data = json.loads(self.path.read_text()) if self.path.exists() else {}
        except (OSError, ValueError) as e:
            raise ConfigError(f"{self.path}: the mapping store is unreadable ({e})") from None
        self.salt: str = data.get("salt") or secrets.token_hex(16)
        self.values: dict[str, dict[str, str]] = data.get("values", {})  # real -> {kind, fake}
        # kept up to date as values are added, so making a fake doesn't rescan every value
        self._taken = {e["fake"] for e in self.values.values()} | set(self.values)
        self._real_words: set[str] = set().union(*(_words(v, e["kind"]) for v, e in self.values.items()))
        self._counts = Counter(e["kind"] for e in self.values.values())
        self._forms_of: dict[str, re.Pattern[str]] = {}  # real value -> the ways it may be written (`forms`)

    def outgoing(
        self, text: str, cls: str, source: Path | None = None, lowered: bool = False
    ) -> tuple[str, dict[str, int], dict[str, list[str]]]:
        """The text as it may cross, the flags (finding counts in `normal` content that stayed), and the
        stand-ins it carries, by type (for the task's ledger).

        Content that is `normal` only by default (not assessed, changed since, or the project default) is
        treated as `sensitive` when the scan finds anything (D20). Only content the user lowered crosses with
        its findings flagged."""
        findings = self._scan(text, source)  # outside the lock: slow, and it takes the map's lock
        if cls == "normal" and findings and not lowered and any(f.kind != "SECRET" for f in findings):
            cls = "sensitive"
        with self._lock:
            self._sent = {}
            if cls == "normal":
                replace = [f for f in findings if f.kind == "SECRET"]
                flags = Counter(f.kind for f in findings if f.kind != "SECRET")
                out = self._rewrite(text, replace, only="SECRET")  # known secrets too
                return out, dict(flags), self._take_sent()
            return self._rewrite(text, findings), {}, self._take_sent()

    def known(self) -> dict[str, str]:
        """Real value -> its type, for the return scan (which never quotes a value)."""
        with self._lock:
            return {real: entry["kind"] for real, entry in self.values.items()}

    def restore_text(self, text: str) -> tuple[str, int]:
        """Real values in place of stand-ins in output meant for the real person; and how many kinds of
        stand-in were put back."""
        with self._lock:
            pairs = sorted(((e["fake"], real) for real, e in self.values.items()), key=lambda p: -len(p[0]))
        count = 0
        for fake, real in pairs:
            if fake in text:
                text, count = text.replace(fake, real), count + 1
        return text, count

    def map_back(self, value: Any) -> Any:
        """Real values in place of their stand-ins, in a call's arguments run on this machine (§4.4)."""
        if isinstance(value, str):
            with self._lock:
                pairs = sorted(
                    ((e["fake"], real) for real, e in self.values.items()), key=lambda p: -len(p[0])
                )
            for fake, real in pairs:
                value = value.replace(fake, real)
            return value
        if isinstance(value, dict):
            return {k: self.map_back(v) for k, v in value.items()}
        if isinstance(value, list):
            return [self.map_back(v) for v in value]
        return value

    def learn(self, text: str, findings: list[Finding]) -> None:
        """Give every value the detectors found its stand-in now."""
        with self._lock:
            found = [f for f in findings if 0 <= f.start < f.end <= len(text)]
            self._nearby = set().union(*(_words(text[f.start : f.end], f.kind) for f in found))
            for f in found:
                self._fake(text[f.start : f.end], f.kind)
            self._nearby = set()
            self._save()

    # ------------------------------------------------------------ scanning and rewriting
    def _scan(self, text: str, source: Path | None) -> list[Finding]:
        name = source.name if source is not None else "text.txt"
        return [f for d in self.smap.detectors() for f in d.scan(name, text)]

    def _rewrite(self, text: str, findings: list[Finding], only: str | None = None) -> str:
        """Replace every finding and known value. Where spans overlap, all of their union is replaced, so
        nothing a detector covered crosses as it is: exact known values get their own stand-ins, and what's
        left of a detector span gets one of its own."""
        exact: list[Span] = []
        for real, entry in self.values.items():  # real values seen before, wherever they appear
            if only is None or entry["kind"] == only:
                exact += [(m.start(), m.end(), entry["kind"]) for m in self._forms(real).finditer(text)]
        found: list[Span] = [(f.start, f.end, f.kind) for f in findings if 0 <= f.start < f.end <= len(text)]
        out, at = [], 0
        self._nearby = set().union(*(_words(text[s:e], k) for s, e, k in exact + found))  # not yet known
        for start, end, spans in _clusters(exact + found):
            out.append(text[at:start])
            out += self._replace_cluster(text, start, end, [s for s in spans if s in exact], spans)
            at = end
        out.append(text[at:])
        self._nearby = set()
        if at:
            self._save()
        return "".join(out)

    def _forms(self, real: str) -> re.Pattern[str]:
        pattern = self._forms_of.get(real)
        if pattern is None:
            pattern = self._forms_of[real] = forms(real, self.values[real]["kind"])
        return pattern

    def _replace_cluster(
        self, text: str, start: int, end: int, exact: list[Span], spans: list[Span]
    ) -> list[str]:
        if len(spans) == 1:
            s, e, kind = spans[0]
            return [self._fake(text[s:e], kind)]
        placed: list[Span] = []  # exact values first, longest first, not overlapping each other
        for s, e, kind in sorted(exact, key=lambda x: x[0] - x[1]):
            if all(e <= ps or pe <= s for ps, pe, _ in placed):
                placed.append((s, e, kind))
        out, at = [], start
        for s, e, kind in sorted(placed):
            out += self._fragment(text, at, s, spans)
            out.append(self._fake(text[s:e], kind))
            at = e
        out += self._fragment(text, at, end, spans)
        return out

    def _fragment(self, text: str, start: int, end: int, spans: list[Span]) -> list[str]:
        """A piece of a cluster outside any exact value: replaced, keeping its outer whitespace."""
        piece = text[start:end]
        core = piece.strip()
        if not core:
            return [piece]
        kind = max((s for s in spans if s[0] < end and start < s[1]), key=lambda s: s[1] - s[0])[2]
        lead = piece[: len(piece) - len(piece.lstrip())]
        trail = piece[len(piece.rstrip()) :]
        return [lead, self._fake(core, kind), trail]

    # ------------------------------------------------------------ fakes
    def _take_sent(self) -> dict[str, list[str]]:
        sent, self._sent = self._sent or {}, None
        return sent

    def _fake(self, real: str, kind: str) -> str:
        fake = self._fake_for(real, kind)
        if self._sent is not None:
            self._sent.setdefault(kind, []).append(fake)
        return fake

    def _fake_for(self, real: str, kind: str) -> str:
        entry = self.values.get(real)
        if entry is None:
            # no part of this value, of any known one, or of one found in the same text yet to be replaced
            real_words = _words(real, kind) | self._nearby | self._real_words
            taken = self._taken
            n = self._counts[kind] + 1
            for attempt in range(200):
                fake = _make(kind, real, n, self._rng(real, attempt))
                if fake not in taken and not (
                    _words(fake, kind) & real_words
                ):  # no shared part: discloses none
                    break
            else:  # no safe fake found: a placeholder, unique by its number, discloses nothing
                fake = PLACEHOLDER.format(kind=kind, n=n)
            entry = self.values[real] = {"kind": kind, "fake": fake}
            self._taken |= {real, fake}
            self._real_words |= _words(real, kind)
            self._counts[kind] += 1
        return entry["fake"]

    def _rng(self, real: str, attempt: int) -> random.Random:
        digest = hashlib.sha256(f"{self.salt}:{attempt}:{real}".encode()).digest()
        return random.Random(int.from_bytes(digest[:8], "big"))

    def _save(self) -> None:
        write_private(self.path, json.dumps({"salt": self.salt, "values": self.values}, indent=1))


NAMED = {"PERSON", "EMAIL_ADDRESS"}  # kinds whose fakes are made of words that could match real ones
LETTERS = r"[^\W\d_]"
AMOUNT_PARTS = re.compile(
    r"(\d{1,3}(?:[,.]\d{3})+|\d+)(?:([.,])(\d{2}))?"
)  # whole part, its separator, cents
NOT_IN_A_NUMBER = (r"(?<!\d)(?<!\d[.,])", r"(?!\d)(?![.,]\d)")


def forms(real: str, kind: str) -> re.Pattern[str]:
    """The ways a known value may be written in what crosses (D30); the value as it is matches anywhere, as
    it always did.

    An amount also without its thousands separators ("48300.00" of "48,300.00"), and with zero cents also
    without them ("48,300", and "48300" from five digits up: a four-digit number alone is too often a year).
    A name also as any run of two or more of its words of three letters or more, in any case ("Oriel
    Thistlewood" of "Oriel Thistlewood-Marchetti"), and each part of its surname of four letters or more, as
    written or in capitals; the surname is the last word, or what comes before a comma ("Smith, John")."""
    exact = re.escape(real)
    if kind == "AMOUNT" and (m := AMOUNT_PARTS.fullmatch(real)):
        whole, sep, cents = m.groups()
        digits = re.sub(r"\D", "", whole)
        written = {f"{digits}{sep}{cents}"} if cents else set()
        if cents in (None, "00"):
            written |= {whole} | ({digits} if len(digits) >= 5 else set())
        if not (written := written - {real}):
            return re.compile(exact)
        before, after = NOT_IN_A_NUMBER
        alts = "|".join(re.escape(w) for w in sorted(written, key=len, reverse=True))
        return re.compile(rf"{exact}|{before}(?:{alts}){after}")
    words = [w for w in re.findall(rf"{LETTERS}+", real) if len(w) >= 3]
    if kind == "PERSON" and words:
        any_word = "|".join(re.escape(w) for w in sorted(set(words), key=len, reverse=True))
        family = real.split(",")[0] if "," in real else real.split()[-1]
        surname = [w for w in re.findall(rf"{LETTERS}+", family) if len(w) >= 4]
        alone = "|".join(re.escape(v) for w in surname for v in (w, w.upper()))
        run = rf"(?i:(?:{any_word})(?:[\s-]+(?:{any_word}))+)"
        either = f"{run}|{alone}" if alone else run
        return re.compile(rf"{exact}|(?<!{LETTERS})(?:{either})(?!{LETTERS})")
    return re.compile(exact)


def _words(text: str, kind: str = "PERSON") -> set[str]:
    """The parts of a value that would disclose it if a fake reused them: the words (letters only, 3 or more,
    case-folded) of a name, or of an email's user and domain (its top-level domain is kept on purpose)."""
    if kind not in NAMED:
        return set()
    if kind == "EMAIL_ADDRESS" and "." in text.rsplit("@", 1)[-1]:
        text = text.rsplit(".", 1)[0]
    return {w.casefold() for w in re.findall(rf"{LETTERS}{{3,}}", text)}


def _clusters(spans: list[Span]) -> list[tuple[int, int, list[Span]]]:
    """Overlapping spans grouped: (start, end of their union, the spans)."""
    groups: list[tuple[int, int, list[Span]]] = []
    for span in sorted(set(spans)):
        if groups and span[0] < groups[-1][1]:
            start, end, members = groups[-1]
            groups[-1] = (start, max(end, span[1]), [*members, span])
        else:
            groups.append((span[0], span[1], [span]))
    return groups


_FAKER = threading.local()  # one Faker per thread (building one is slow), reseeded for every fake


def _make(kind: str, real: str, n: int, rng: random.Random) -> str:
    faker = getattr(_FAKER, "instance", None)
    if faker is None:
        faker = _FAKER.instance = Faker()
    faker.seed_instance(rng.getrandbits(64))
    if kind == "PERSON":  # a surname alone stays one word, and capitals stay capitals
        words = len(real.split())
        fake = " ".join(
            [faker.first_name()] * (words > 1) + [faker.last_name() for _ in range(max(1, words - 1))]
        )
        return fake.upper() if real.isupper() else fake
    if kind == "EMAIL_ADDRESS":
        tld = real.rsplit(".", 1)[-1] if "." in real.rsplit("@", 1)[-1] else "com"
        return f"{faker.user_name()}@{faker.domain_word()}.{tld}"
    if kind == "PHONE_NUMBER":
        return _phone(real, rng)
    if kind == "IBAN_CODE":
        return _iban(real, rng)
    if kind == "CREDIT_CARD":
        return _card(real, rng)
    if kind == "AMOUNT":  # same layout and leading digit: the money band stays (R2.11)
        return _same_layout(real, rng, first=next((c for c in real if c.isdigit()), ""))
    if kind == "US_SSN":
        return _same_layout(real, rng, first=str(rng.randint(100, 665)))
    return PLACEHOLDER.format(kind=kind, n=n)


def _same_layout(real: str, rng: random.Random, first: str = "") -> str:
    """Every digit replaced, separators kept; `first` replaces the leading digits."""
    out, pending = [], list(first)
    for c in real:
        if c.isdigit():
            out.append(pending.pop(0) if pending else str(rng.randint(0, 9)))
        else:
            out.append(c)
    return "".join(out)


def _phone(real: str, rng: random.Random) -> str:
    """Keeps a leading +country code and the layout."""
    match = re.match(r"\+\d{1,3}", real)
    head = (
        match.group(0)
        if match and len(real) > len(match.group(0)) and not real[len(match.group(0))].isdigit()
        else ""
    )
    return head + _same_layout(real[len(head) :], rng)


def _iban(real: str, rng: random.Random) -> str:
    """Same country and length, same kind of character in each place, a valid checksum."""
    compact = real.replace(" ", "")
    country = compact[:2]
    bban = "".join(
        str(rng.randint(0, 9)) if c.isdigit() else rng.choice(string.ascii_uppercase) for c in compact[4:]
    )
    numeric = "".join(str(int(c, 36)) for c in bban + country + "00")
    check = 98 - int(numeric) % 97
    fake = f"{country}{check:02d}{bban}"
    if " " in real:  # keep the grouping
        fake = " ".join(fake[i : i + 4] for i in range(0, len(fake), 4))
    return fake


def _card(real: str, rng: random.Random) -> str:
    digits = [c for c in real if c.isdigit()]
    body = [digits[0]] + [str(rng.randint(0, 9)) for _ in digits[1:-1]]
    total = 0
    for i, d in enumerate(reversed(body)):
        x = int(d) * (2 if i % 2 == 0 else 1)
        total += x - 9 if x > 9 else x
    body.append(str((10 - total % 10) % 10))
    it = iter(body)
    return "".join(next(it) if c.isdigit() else c for c in real)
