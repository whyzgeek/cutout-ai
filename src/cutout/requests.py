"""Requests to the user: calls outside a delegation's scope, or that the driver harness's rules mark `ask`
(check-sequence steps 4 and 5; architecture §3.5).

The hub writes each request's text itself. The delegate's call is held until the user answers through the
driver: `approve(request_id, choice, text)` counts only when `text` is the hub's text (only whitespace
may differ: OpenCode shows the call's text on one line), so what the user reads above OpenCode's prompt
is the hub's wording, not something a tricked model rewrote. Calls arriving
together from one delegation are grouped into one request (R3.6). "always" covers later matching calls of the
same task and is stored as a project rule the user can see (`.cutout/rules.json`).
"""

from __future__ import annotations

import asyncio
import json
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

from cutout.config import STATE_DIR, ConfigError

RequestLog = Callable[..., None]  # (delegation id, kind, text, **details) -> the crossing log (R2.8d, R8.2)
GROUP_WINDOW = 0.3  # seconds a new request waits for related calls before the driver sees it
Choice = Literal["once", "always"]


class RequestError(ValueError):
    """An answer the hub refuses; the message says why, for the driver model."""


def text_mismatch(request_id: str, given: str, wanted: str) -> str | None:
    """Why `given` isn't the request's text, or None when it is. Only whitespace may differ: OpenCode shows an
    approve call's text with line breaks as spaces, so the user reads the same words either way. The reason
    says where the two part, counted in the request's own text, so a model that lost a character in the copy
    can put it back."""
    a, positions = _collapsed(wanted)
    b, _ = _collapsed(given)
    if a == b:
        return None
    at = next((i for i, (x, y) in enumerate(zip(a, b, strict=False)) if x != y), min(len(a), len(b)))
    where = positions[at] if at < len(positions) else len(wanted)
    return (
        f"the text doesn't match the request's text at character {where + 1}: expected "
        f"{a[max(0, at - 25) : at + 25]!r}, got {b[max(0, at - 25) : at + 25]!r}; nothing was approved. "
        f"Pass all of {request_id}'s text, from its first line to its end."
    )


def _collapsed(text: str) -> tuple[str, list[int]]:
    """The text with each run of whitespace as one space and none at the ends, and where each of its
    characters is in the text."""
    out: list[str] = []
    positions: list[int] = []
    for word in re.finditer(r"\S+", text):
        if out:
            out.append(" ")
            positions.append(word.start() - 1)
        out.append(word.group())
        positions.extend(range(word.start(), word.end()))
    return "".join(out), positions


@dataclass
class Item:
    """One held call."""

    tool: str
    path: str  # project-relative
    why: str  # "scope", "driver ask" or "sensitive"
    reason: str  # the delegate's own reason, if it gave one
    exposure: str  # what crosses if approved, in the hub's words
    answer: asyncio.Future[str | None] = field(repr=False)  # None: approved; text: the refusal


@dataclass
class Request:
    id: str
    delegation: str
    task: str
    header: str  # "Delegate d1 (profile p, sends to x)"
    providers: list[str]
    items: list[Item]
    custom: str | None = None  # a request about the delegation itself (a budget), in the hub's words
    choices: tuple[str, ...] = ("once", "always")
    shown: bool = False  # returned by `wait`: from now on, new calls make a new request
    ready_at: float = 0.0  # loop time after which the driver sees it (related calls may still join)

    @property
    def text(self) -> str:
        if self.custom is not None:
            return self.custom
        if len(self.items) == 1:
            item = self.items[0]
            lines = [f"{self.header} asks to {_ask(item)}", f"If you approve, {item.exposure}"]
            if item.reason:
                lines.append(f"The delegate's own words: {_quoted(item.reason)}")
            return "\n".join(lines)
        lines = [f"{self.header} asks for {len(self.items)} things:"]
        for n, item in enumerate(self.items, 1):
            line = f"{n}. {_ask(item)} If you approve, {item.exposure}"
            if item.reason:
                line += f" The delegate's own words: {_quoted(item.reason)}"
            lines.append(line)
        return "\n".join(lines)


def _quoted(reason: str) -> str:
    """The delegate's reason as one quoted line, so it can't pose as the hub's own text."""
    flat = " ".join("".join(c if c.isprintable() else " " for c in reason).split())
    return '"' + flat[:200].replace('"', "'") + '"'


def _ask(item: Item) -> str:
    if item.why == "driver ask":
        return f"{item.tool} {item.path}; the driver harness's permissions ask before this."
    if item.why == "sensitive":
        return f"{item.tool} {item.path}, a sensitive file."
    return f"{item.tool} {item.path}, which is outside its scope."


class Requests:
    def __init__(
        self, project: Path, on_new: Callable[[], None], hold_timeout: float, log: RequestLog
    ) -> None:
        self.rules_path = project / STATE_DIR / "rules.json"
        self._log = log
        self.pending: dict[str, Request] = {}
        self._count = 0
        self._on_new = on_new
        self.hold_timeout = hold_timeout
        try:
            data = json.loads(self.rules_path.read_text()) if self.rules_path.exists() else {}
        except (OSError, ValueError) as e:
            raise ConfigError(f"{self.rules_path}: the project's rules are unreadable ({e})") from None
        self.always: list[dict[str, Any]] = data.get("always", [])

    def covered(self, task: str, tool: str, path: str, providers: list[str]) -> bool:
        """An earlier "always" answer for this task covers the call, if it goes to the same providers."""
        want = {"task": task, "tool": tool, "path": path, "providers": sorted(providers)}
        return any({k: r.get(k) for k in want} == want for r in self.always)

    async def hold(
        self, delegation: str, task: str, header: str, providers: list[str], item_args: dict[str, str]
    ) -> str | None:
        """Hold a call until the user answers. Returns None when approved, or the refusal text."""
        item = Item(**item_args, answer=asyncio.get_running_loop().create_future())
        open_ = next((r for r in self.pending.values() if r.delegation == delegation and not r.shown), None)
        if open_ is None:
            self._count += 1
            open_ = Request(f"r{self._count}", delegation, task, header, sorted(providers), [])
            self.pending[open_.id] = open_
        open_.items.append(item)
        loop = asyncio.get_running_loop()
        open_.ready_at = loop.time() + GROUP_WINDOW
        loop.call_later(GROUP_WINDOW + 0.01, self._on_new)
        try:
            return await asyncio.wait_for(asyncio.shield(item.answer), self.hold_timeout)
        except TimeoutError:
            open_.items.remove(item)
            if not open_.items:
                self.pending.pop(open_.id, None)
            hours = self.hold_timeout / 3600
            return f"refused: no answer from the user within {hours:g} hours"

    async def hold_delegation(
        self, delegation: str, task: str, providers: list[str], text: str, rule: str = "budget"
    ) -> str | None:
        """Hold the delegation itself on a question only "once" can answer (a budget, mode `ask`)."""
        request_id, answer = self.open_hold(delegation, task, providers, text, rule)
        try:
            return await asyncio.wait_for(asyncio.shield(answer), self.hold_timeout)
        except TimeoutError:
            self.pending.pop(request_id, None)
            return f"refused: no answer from the user within {self.hold_timeout / 3600:g} hours"

    def open_hold(
        self, delegation: str, task: str, providers: list[str], text: str, rule: str, shown: bool = False
    ) -> tuple[str, asyncio.Future[str | None]]:
        """A question only "once" can answer, with the hub's text; its answer resolves the future (None:
        approved, else the refusal). `shown`: the driver gets it directly, not through `wait`."""
        loop = asyncio.get_running_loop()
        item = Item("delegation", "", rule, "", "", answer=loop.create_future())
        self._count += 1
        request = Request(
            f"r{self._count}", delegation, task, "", sorted(providers), [item], custom=text, choices=("once",)
        )
        request.shown = shown
        self.pending[request.id] = request
        loop.call_soon(self._on_new)
        return request.id, item.answer

    def has_pending(self, delegation: str) -> bool:
        return any(r.delegation == delegation for r in self.pending.values())

    def ready(self, delegations: set[str] | None = None) -> list[Request]:
        """Requests the driver hasn't seen yet and that have had time to gather related calls."""
        now = asyncio.get_running_loop().time()
        return [
            r
            for r in self.pending.values()
            if not r.shown and now >= r.ready_at and (delegations is None or r.delegation in delegations)
        ]

    def waiting(self, delegations: set[str] | None = None) -> list[dict[str, str]]:
        """Requests shown before and still unanswered: the driver may have lost them (a rejected OpenCode
        prompt ends its turn), so `wait` lists them again."""
        return [
            {"request": r.id, "id": r.delegation, "text": r.text}
            for r in self.pending.values()
            if r.shown and (delegations is None or r.delegation in delegations)
        ]

    def take_events(self, delegations: set[str] | None = None) -> list[dict[str, Any]]:
        events = []
        for r in self.ready(delegations):
            r.shown = True
            self._log(r.delegation, "request", r.text, request=r.id)
            events.append(
                {
                    "id": r.delegation,
                    "type": "request",
                    "request": r.id,
                    "text": r.text,
                    "choices": list(r.choices),
                }
            )
        return events

    def approve(self, request_id: str, choice: Choice, text: str) -> Request:
        request = self._pending(request_id, text)
        if choice not in request.choices:
            raise RequestError(f"{request_id} takes only {' or '.join(request.choices)}")
        if choice == "always":
            for item in request.items:
                rule = {
                    "task": request.task,
                    "tool": item.tool,
                    "path": item.path,
                    "providers": request.providers,
                }
                if not self.covered(request.task, item.tool, item.path, request.providers):
                    self.always.append({**rule, "granted": datetime.now(UTC).isoformat(timespec="seconds")})
            self._save()
        self._log(request.delegation, "approved", request.text, request=request.id, choice=choice)
        self._answer(request, None)
        return request

    def deny(self, request_id: str, reason: str, sent: dict[str, list[str]] | None = None) -> Request:
        request = self._pending(request_id, None)
        self._log(request.delegation, "denied", reason, request=request.id, sent=sent or {})
        self._answer(request, f"refused by the user: {reason}")
        return request

    def drop(self, delegation: str, why: str) -> None:
        """The delegation ended: release its held calls with a refusal."""
        for r in [r for r in self.pending.values() if r.delegation == delegation]:
            self._answer(r, why)

    def _pending(self, request_id: str, text: str | None) -> Request:
        request = self.pending.get(request_id)
        if request is None or not request.shown:
            raise RequestError(f"there is no pending request {request_id!r}")
        if text is not None and (why := text_mismatch(request_id, text, request.text)):
            raise RequestError(why)
        return request

    def _answer(self, request: Request, refusal: str | None) -> None:
        self.pending.pop(request.id, None)
        for item in request.items:
            if not item.answer.done():
                item.answer.set_result(refusal)

    def _save(self) -> None:
        self.rules_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.rules_path.with_suffix(".tmp")
        tmp.write_text(json.dumps({"always": self.always}, indent=1))
        tmp.replace(self.rules_path)
