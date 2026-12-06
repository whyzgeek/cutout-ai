"""Delegations: start a delegate on a part of a task, collect its events for `wait` (architecture §3.3).

M1 runs the delegate as a local process over ACP; containers come in M2. A delegate gets a scrubbed
environment (its credential variable only), an empty working folder, and the proxied-tools channel as its
only way to the project.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import re
import shutil
import tempfile
import time
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from acp.exceptions import RequestError as AcpRequestError
from mcp import types

from cutout.budget import Budgets
from cutout.checkpoint import Checkpoint, Checkpoints
from cutout.classes import SensitivityMap
from cutout.config import FILE_NAME, STATE_DIR, Config, Profile
from cutout.delegates import adapters, images
from cutout.delegates.acp import McpEndpoint, Session, SessionSpec, TurnResult, open_session
from cutout.delegates.api_agent import ApiSession, open_api_session
from cutout.delegates.container import WORK as CONTAINER_WORK
from cutout.delegates.container import Bridge, ContainerError, Containers
from cutout.delegates.egress import Egress
from cutout.executors.mcp_relay import RelayError, Relays
from cutout.executors.sandbox import Sandbox
from cutout.history import History, Past, UndoError
from cutout.ledger import Ledgers
from cutout.log import CrossingLog
from cutout.permissions import Permissions, wildcard
from cutout.pipeline import Pipeline
from cutout.plugin_channel import Channel
from cutout.prompts import for_profiles
from cutout.proxied_tools import ProxiedTools, preview
from cutout.quotes import QuoteCheck
from cutout.requests import Requests
from cutout.runs import RunRefused, UsageLimit
from cutout.scan import scan as return_scan
from cutout.scope import ResolvedScope, Scope
from cutout.standins import StandIns
from cutout.tools import ToolError, Tools

CANCEL_TIMEOUT = 30.0
MAX_WAIT = 600.0  # each `wait` returns within this; the driver calls again (M0 check 4)
CONSULT_FILE_LIMIT = 200_000  # bytes per file sent with a consult
CONSULT_TOTAL_LIMIT = 400_000  # characters in a whole consult
DATA_URI = re.compile(r"data:[\w.+/-]+;base64,", re.IGNORECASE)  # an embedded image or document
SUMMARY_CHARS = 600

EGRESS_PORTS = (3128, 3129)  # the egress proxy on the container's loopback


class DelegationError(ValueError):
    """The delegation can't start; the message says why, for the driver model."""


@dataclass
class Delegation:
    id: str
    task: str
    profile_id: str
    profile: Profile
    brief: str
    scope: ResolvedScope
    driver_model: str
    group: str | None = None  # an independence group: no provider in common with the others in it
    runner: asyncio.Task[None] | None = field(default=None, repr=False)
    model_gate: Callable[[], str | None] = field(default=lambda: "the harness hasn't started", repr=False)
    checkpoint: Checkpoint | None = None
    extra_writes: list[Path] = field(default_factory=list)  # approved writes outside the write scope
    after: dict[str, str] = field(default_factory=dict)  # the scope as it left it
    undone: bool = False
    replies: asyncio.Queue[str | None] = field(default_factory=asyncio.Queue, repr=False)  # follow-up turns
    open: bool = False  # done, with its session kept open for a reply (R6.4)

    def overlaps(self, other: Delegation) -> bool:
        """Write scopes that share a path: they can't run together, or undo couldn't separate them (R6.1)."""
        mine, theirs = [*self.scope.write, *self.extra_writes], [*other.scope.write, *other.extra_writes]
        return any(a.is_relative_to(b) or b.is_relative_to(a) for a in mine for b in theirs)


class Delegations:
    def __init__(self, cfg: Config, project: Path, smap: SensitivityMap, permissions: Permissions) -> None:
        self.cfg = cfg
        # each profile's model's texts (preamble, tool descriptions), read and checked once
        self.texts = for_profiles(cfg)
        self.smap = smap
        self.permissions = permissions
        self.project = project.resolve()
        self.standins = StandIns(self.project, smap)
        self.quotes = QuoteCheck(self.project, smap, lambda: self.standins.known())
        self.checkpoints = Checkpoints(self.project)
        self.history = History(self.project)  # finished delegations, across hub restarts
        self.budgets = Budgets(cfg, self.project)
        self.sandbox = Sandbox(cfg.sandbox)
        self.relays = Relays(cfg.driver, self.project / STATE_DIR / "log")
        self.ledgers = Ledgers(self.project)
        self.tools = Tools(self.project)
        self.channel = Channel(self.project)
        d = cfg.delegates
        self.containers = Containers(d.docker, self.project, d.container_memory, d.container_pids)
        self.egress = Egress(self.project / STATE_DIR / "log" / "egress.log")
        self.started = time.strftime("%Y%m%dT%H%M%S")  # names this hub's delegate logs (ids restart per hub)
        self.plugin_runs: dict[str, tuple[str, asyncio.Future[str]]] = {}  # run id -> (delegation, denial)
        self._runs = 0
        self.current_model: str | None = None  # the driver model last reported
        self.finished: dict[str, Delegation] = {}
        self.log = CrossingLog(self.project)
        self.running: dict[str, Delegation] = {}
        self._events: list[dict[str, Any]] = []
        self._changed = asyncio.Condition()
        self.requests = Requests(self.project, self._poke, cfg.delegates.hold_timeout, self._request_log)
        self._pokes: set[asyncio.Future[None]] = set()
        # consults waiting for the user's answer (mode `ask`, a sensitive file), by what they'd send
        self._consult_holds: dict[tuple[str, str, str], _ConsultHold] = {}

    def start(
        self, task: str, profile: str, brief: str, scope: Scope, driver_model: str, group: str | None = None
    ) -> str:
        """Check and start a delegation; returns its id at once."""
        resolved = ResolvedScope.of(self.project, scope)
        p = self._check_profile(profile)
        self._check_quotes("brief", brief)
        self._check_group(task, group, profile, p)
        d = Delegation(
            f"d{self.history.next_number()}", task, profile, p, brief, resolved, driver_model, group=group
        )
        if group is not None:
            self.ledgers.join(task, group, d.id, p.providers)
        self.running[d.id] = d
        d.runner = asyncio.create_task(self._run(d))
        return d.id

    async def wait(self, ids: list[str], timeout: float) -> dict[str, Any]:
        """Events for these delegations (all when none are named): once there are some, or at the timeout."""
        wanted = set(ids)

        scope = wanted or None

        def mine(e: dict[str, Any]) -> bool:
            return not wanted or e["id"] in wanted

        def ready() -> bool:  # an event, a request to show, or nothing left that could send one
            return (
                any(mine(e) for e in self._events)
                or bool(self.requests.ready(scope))
                or not any(mine({"id": i}) for i in self.running)
            )

        with contextlib.suppress(TimeoutError):
            async with asyncio.timeout(max(0.0, min(timeout, MAX_WAIT))), self._changed:
                await self._changed.wait_for(ready)
        waiting = self.requests.waiting(scope)  # shown earlier, still unanswered
        events = self.requests.take_events(scope) + [e for e in self._events if mine(e)]
        self._events = [e for e in self._events if not mine(e)]
        running = sorted(i for i in self.running if not wanted or i in wanted)
        return {"events": events, "running": running, **({"waiting": waiting} if waiting else {})}

    async def cancel(self, did: str) -> None:
        """Stop a delegate and its held calls."""
        d = self.running.get(did)
        if d is None:
            raise DelegationError(f"no running delegation {did!r}")
        if d.runner:
            d.runner.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await asyncio.wait_for(asyncio.shield(d.runner), CANCEL_TIMEOUT)
        await self._event(d, True, type="cancelled")  # only if the runner hadn't ended it meanwhile

    async def undo(self, did: str, force: bool = False) -> dict[str, Any]:
        """Restore a finished delegation's write scope from its checkpoint (see history.History.undo), also
        for delegations a hub before this one ran."""
        if did in self.running:
            raise DelegationError(f"{did} is still running: `cancel` it first")
        running = {i: self._writes(other) for i, other in self.running.items()}
        try:
            restored, removed = await asyncio.to_thread(
                self.history.undo, self.checkpoints, did, force, running
            )
        except UndoError as e:
            raise DelegationError(str(e)) from None
        d = self.finished.get(did)
        if d is not None:
            d.undone = True
            if d.open:  # its session closes: a reply would build on files that are gone
                d.replies.put_nowait(None)
        return {"undone": did, "restored": restored, "removed": removed}

    def _writes(self, d: Delegation) -> list[str]:
        return [self.history.rel(p) for p in [*d.scope.write, *d.extra_writes]]

    async def prepare(self, scope: Scope) -> None:
        """Start the driver MCP servers a scope names; a server that doesn't start is reported (R9.6). A scope
        that names the driver's plugin tools waits for the plugin's hello, which lists them."""
        try:
            await self.relays.start(self.relays.names(scope.tools))
        except RelayError as e:
            raise DelegationError(str(e)) from None
        named = [t for t in self.cfg.driver.plugin_tools if any(wildcard(p, t) for p in scope.tools)]
        if named and not await self.channel.tools_reported(named):
            raise DelegationError(
                f"the driver plugin hasn't reported its tools ({', '.join(named)}): it isn't loaded, so the "
                "delegation can't use them (`cutout doctor`, then `cutout init` to install it again)"
            )

    def discard_answer(self, arguments: dict[str, Any]) -> None:
        self.channel.discard(arguments)

    def known_request(self, request_id: str) -> bool:
        """Whether an approval would have anything to approve (checked before waiting for an answer)."""
        return (
            request_id in self.requests.pending
            or request_id.startswith(
                ("m", "l", "t")
            )  # map review, lowering, sharing: checked by their owners
        )

    async def user_answer(self, arguments: dict[str, Any]) -> str:
        """`once` if the thin driver plugin reported that the user answered "once" to OpenCode's prompt for
        this exact `approve` call (D18); otherwise why it doesn't count."""
        if not self.channel.loaded:
            return (
                "the Cutout driver plugin isn't loaded, so the user's answer can't be checked: approvals are "
                "off. Tell the user (see the setup notes)"
            )
        answer = await self.channel.answer(arguments)
        if answer is None:
            return "no answer from the user was reported for this exact call; ask the user again"
        if answer != "once":
            return (
                f'the user answered "{answer}" in OpenCode: only "once" approves a Cutout request. The '
                'request stays pending: ask the user again, and to choose "once"'
            )
        return "once"

    async def plugin_run(self, d: Delegation, tool: str, arguments: dict[str, Any]) -> str:
        """A delegate's call to one of the driver's plugin tools, the slow path (D17): the driver runs it, and
        the delegate gets the output the plugin reported from the real run, never the model's own words."""
        if not self.channel.loaded:
            raise RunRefused(
                "the driver's plugin tools aren't available: the Cutout driver plugin isn't loaded"
            )
        self._runs += 1
        run_id = f"p{self._runs}"
        denial: asyncio.Future[str] = asyncio.get_running_loop().create_future()
        self.plugin_runs[run_id] = (d.id, denial)
        await self._event(d, False, type="plugin_tool_run", run=run_id, tool=tool, args=arguments)
        output: asyncio.Future[str | None] = asyncio.ensure_future(
            self.channel.run_output(tool, arguments, self.cfg.delegates.hold_timeout)
        )
        try:
            waiting: set[asyncio.Future[Any]] = {output, denial}
            done, _ = await asyncio.wait(waiting, return_when=asyncio.FIRST_COMPLETED)
        finally:
            self.plugin_runs.pop(run_id, None)
            output.cancel()
        if denial in done:
            raise RunRefused(f"refused by the driver: {denial.result()}")
        result = output.result()
        if result is None:
            raise RunRefused("the driver didn't run the tool in time")
        return result

    def deny_run(self, run_id: str, reason: str) -> bool:
        found = self.plugin_runs.get(run_id)
        if found is None:
            return False
        if not found[1].done():
            found[1].set_result(reason)
        return True

    async def open(self) -> None:
        """Start what the hub serves besides the driver tools, and clear what a gone hub left behind."""
        await self.channel.start()  # where the thin driver plugin reports (D17, D18)
        if any(p.isolation == "container" for p in self.cfg.profiles.values()):
            await asyncio.to_thread(self.containers.remove_stale)

    async def close(self) -> None:
        await self.channel.stop()
        await self.relays.close()
        tasks = [d.runner for d in [*self.running.values(), *self.finished.values()] if d.runner]
        for t in tasks:
            t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        await asyncio.to_thread(self.containers.remove_mine)

    def _poke(self) -> None:
        """Wake `wait`: a request may be ready to show."""

        async def notify() -> None:
            async with self._changed:
                self._changed.notify_all()

        task = asyncio.ensure_future(notify())
        self._pokes.add(task)
        task.add_done_callback(self._pokes.discard)

    async def _event(self, d: Delegation, final: bool, **event: Any) -> None:
        """Queue an event; a delegation ends once: a second final event is dropped. A final event carries the
        return scan's flags (R7.4)."""
        if final and d.checkpoint is not None and d.id in self.running:  # what it left behind, for `undo`
            d.after = await asyncio.to_thread(self.checkpoints.fingerprint, d.checkpoint)
            cp = d.checkpoint
            self.history.add(
                Past(
                    d.id,
                    d.task,
                    self._writes(d),
                    {"name": cp.name, "roots": [self.history.rel(r) for r in cp.roots], "ref": cp.ref},
                    self.history.next_order(),
                    d.after,
                )
            )
            flags = await asyncio.to_thread(self._return_scan, d)
            if flags:
                event["scan"] = flags
                self._crossing(d, "return_scan", "", flags=flags)
        async with self._changed:
            if final:
                if self.running.pop(d.id, None) is None:
                    return
                self.finished[d.id] = d
            self._events.append({"id": d.id, **event})
            self._changed.notify_all()

    def _request_log(self, did: str, kind: str, text: str, **extra: Any) -> None:
        d = self.running.get(did) or self.finished.get(did)
        if d is not None:
            self._crossing(d, kind, text, **extra)

    def driver_model_now(self, model: str | None) -> None:
        """The driver reports its model: crossings from now on are logged under it (R1.5, §5.5)."""
        if model:
            self.current_model = model

    def _asks(self) -> bool:
        """Mode `ask` (R2.7): the user approves each delegation, consult and reply as it would cross."""
        return self.cfg.project.mode == "ask"

    def _crossing(self, d: Delegation, kind: str, text: str, approved: bool = False, **extra: Any) -> None:
        """Log what crossed; `approved`: the user approved it (its text, or a file in it)."""
        if approved:
            extra["approved"] = True
        if kind in (
            "brief",
            "tool_result",
            "consult",
            "refusal",
            "denied",
        ):  # what crossed: the task's ledger (R2.12)
            self.ledgers.add(d.task, d.profile.providers, extra.get("sent") or {}, extra.get("flags") or {})
        self.log.write(
            delegation=d.id,
            task=d.task,
            profile=d.profile_id,
            providers=d.profile.providers,
            driver_model=self.current_model or d.driver_model,
            kind=kind,
            **extra,
            text=text,
        )

    async def _run(self, d: Delegation) -> None:
        pipeline = Pipeline(d.scope, self.smap, self.permissions)
        providers = ", ".join(d.profile.providers)
        tools = ProxiedTools(
            pipeline=pipeline,
            standins=self.standins,
            extend=lambda path: self._extend(d, path),
            run_command=lambda command, workdir, timeout: self.sandbox.run(
                command,
                d.scope,
                workdir,
                d.scope.scope.network,
                timeout,
                self._policy(d.scope.scope.network, d),
            ),
            max_timeout=self.cfg.sandbox.max_timeout,
            crossing=lambda kind, text, details: self._crossing(d, kind, text, **details),
            asker=_Asker(self.requests, d, f"Delegate {d.id} (profile {d.profile_id}, sends to {providers})"),
            providers=providers,
            relay=self.relays,
            relay_servers=self.relays.names(d.scope.scope.tools),
            plugins=_Plugins(self, d),
            descriptions=self.texts[d.profile_id].sections("delegate-tools.md"),
            quotes=self.quotes,
            ready=lambda: d.model_gate(),
        )
        work = Path(tempfile.mkdtemp(prefix=f"cutout-{d.id}-"))
        try:
            async with self._changed:  # queued behind earlier delegations whose write scopes overlap
                await self._changed.wait_for(lambda: not self._blocking(d))
            brief, _, sent = await asyncio.to_thread(self.standins.outgoing, d.brief, "sensitive")
            if self._asks():  # R2.7: the user sees what would cross, and approves it
                refusal = await self.requests.hold_delegation(
                    d.id, d.task, d.profile.providers, self._ask_text(d, brief), rule="mode ask"
                )
                if refusal is not None:
                    await self._event(
                        d, True, type="failed", reason=f"the user declined: {refusal}", wrote=[]
                    )
                    return
            over_budget = False
            reached = self.budgets.reached(d.task, d.profile_id, d.profile)
            if reached:  # a budget is used up: the user decides (R4.4)
                text = (
                    f"Delegation {d.id} (task {d.task}, profile {d.profile_id}) has reached a budget: "
                    f"{'; '.join(reached)}. If you approve, it runs one turn anyway."
                )
                refusal = await self.requests.hold_delegation(d.id, d.task, d.profile.providers, text)
                over_budget = refusal is None  # the user said: one turn anyway, so no budget cap on it
                if refusal is not None:
                    await self._event(
                        d, True, type="failed", reason=f"stopped at a budget: {refusal}", wrote=[]
                    )
                    return
            d.checkpoint = await asyncio.to_thread(self.checkpoints.take, d.id, d.scope.write, self._secret)
            await tools.start()
            prompt = f"{d.scope.preamble(self.texts[d.profile_id])}\n\n{brief}"
            endpoint = McpEndpoint("cutout", tools.url, tools.token)
            async with self._session(d, work, endpoint, tools.port) as session:
                d.model_gate = (
                    session.client.model_ok
                )  # no tool call runs for a model that isn't the profile's
                self._crossing(d, "brief", prompt, sent=sent, approved=self._asks())
                while True:
                    result, cost = await self._turn(d, session, prompt, over_budget)
                    over_budget = False
                    if (
                        result.stop != "end_turn"
                    ):  # model check, timeout, cut off, refused: the session closes
                        break
                    await self._event(d, True, **self._done(result, cost, tools))  # open for a reply
                    follow_up = await self._follow_up(d)
                    if follow_up is None:  # closed: idle too long, undone, or the hub stopping
                        return
                    prompt = follow_up
            # the session (and its container) is closed before the last event
            if result.stop == "wrong_model":  # R4.7: stopped at the first reply from another model
                reason = f"model check: {result.model_problem}; stopped"
                await self._event(d, True, type="failed", reason=reason, wrote=tools.wrote)
            else:
                await self._event(d, True, **self._done(result, cost, tools))
        except asyncio.CancelledError:
            raise
        except Exception as e:
            resets = _limit_reset(e)  # the delegate's own usage limit
            if resets is not None:  # reported once, never retried (R4.5)
                await self._event(
                    d, True, type="usage_limit", profile=d.profile_id, resets=resets, wrote=tools.wrote
                )
            else:
                await self._event(
                    d, True, type="failed", reason=f"{type(e).__name__}: {e}"[:500], wrote=tools.wrote
                )
        finally:
            self.requests.drop(d.id, "refused: the delegation ended")
            await tools.stop()
            shutil.rmtree(work, ignore_errors=True)

    async def _follow_up(self, d: Delegation) -> str | None:
        """The next turn's prompt, as it crosses: the driver's reply, approved by the user first in mode `ask`
        (R2.7: a reply can carry a whole follow-up task). None when the session closes."""
        while True:
            text = await self._next_reply(d)
            if text is None:
                return None
            prompt, _, sent = await asyncio.to_thread(self.standins.outgoing, text, "sensitive")
            if self._asks():
                ask = (
                    f"Reply to delegate {d.id} (task {d.task}, profile {d.profile_id}), which sends to "
                    f"{', '.join(d.profile.providers)}, as it would cross (stand-ins in place of protected "
                    f"values):\n{prompt}"
                )
                refusal = await self.requests.hold_delegation(
                    d.id, d.task, d.profile.providers, ask, rule="mode ask"
                )
                if refusal is not None:  # nothing crossed; the session stays open for another reply
                    await self._event(d, True, type="reply_declined", reason=f"the user declined: {refusal}")
                    continue
            self._crossing(d, "reply", prompt, sent=sent, approved=self._asks())
            return prompt

    def _consult_approval(
        self, task: str, profile: str, p: Profile, prompt: str, text: str, rule: str
    ) -> dict[str, Any] | None:
        """A consult the user approves first (mode `ask`, R2.7; a sensitive file, D22b): the first call
        returns a request for the user; after their "once", the same consult runs (once). None when approved;
        raises when declined or still waiting. An unanswered request lapses after the hold timeout."""
        now = time.monotonic()
        for stale, old in list(self._consult_holds.items()):
            if now - old.at > self.requests.hold_timeout:
                del self._consult_holds[stale]
                self.requests.pending.pop(old.request, None)
        key = (task, profile, prompt)
        held = self._consult_holds.get(key)
        if held is None:
            request_id, answer = self.requests.open_hold("consult", task, p.providers, text, rule, True)
            self._consult_holds[key] = _ConsultHold(request_id, answer, now)
            return {
                "approval": {"request": request_id, "text": text},
                "next": "show the user this request, pass their answer to `approve`, then call consult again "
                "with the same arguments",
            }
        if not held.answer.done():
            raise DelegationError(f"the consult waits for the user's answer to {held.request}")
        del self._consult_holds[key]
        if held.answer.result() is not None:
            raise DelegationError(f"the user declined the consult: {held.answer.result()}")
        return None

    @staticmethod
    def _consult_text(
        profile: str, p: Profile, question: str, files: list[tuple[_Attached, str]], sensitive: list[str]
    ) -> str:
        """The hub's own words for a consult the user approves: who gets it, the question and the start of
        each file, as they would cross."""
        lines = [f"Consult profile {profile}, which sends to {', '.join(p.providers)}."]
        if sensitive:
            lines.append(
                f"It sends sensitive file(s) {', '.join(sensitive)}: only the values the detectors know are "
                "replaced by stand-ins; every other word crosses as it is."
            )
        lines.append(f"As it would cross (stand-ins in place of protected values), the question:\n{question}")
        lines += [f"File {a.rel} ({a.cls}):\n{preview(out)}" for a, out in files]
        return "\n".join(lines)

    def _ask_text(self, d: Delegation, brief: str) -> str:
        """The hub's own words for a mode-`ask` request: who gets what, and what the delegate may touch."""
        scope = d.scope.scope
        parts = [
            f"write: {', '.join(scope.write) or 'nothing'}",
            f"read: {', '.join(scope.read) or 'nothing'}",
        ]
        if scope.tools:
            parts.append(f"tools: {', '.join(scope.tools)}")
        if scope.network:
            parts.append("network: on")
        return (
            f"Delegate {d.id} (task {d.task}) to profile {d.profile_id}, which sends to "
            f"{', '.join(d.profile.providers)}. It may use {'; '.join(parts)}. The brief, as it would cross "
            f"(stand-ins in place of protected values):\n{brief}"
        )

    @staticmethod
    def _done(result: TurnResult, cost: dict[str, float], tools: ProxiedTools) -> dict[str, Any]:
        """A done event: how the turn stopped, its summary, what it wrote, its cost and flags."""
        return {
            "type": "done",
            "stop": result.stop,
            **({"model": result.models[-1]} if result.models else {}),
            **({"list_cost_usd": result.list_cost_usd} if result.list_cost_usd is not None else {}),
            "summary": result.message[-SUMMARY_CHARS:],
            "wrote": tools.wrote,
            "cost": cost,
            **({"flags": dict(tools.flags)} if tools.flags else {}),
        }

    async def _turn(
        self, d: Delegation, session: Session, prompt: str, over_budget: bool
    ) -> tuple[TurnResult, dict[str, float]]:
        """One turn, within the turn timeout and the budgets left (unless the user approved going over)."""
        timeout = self.cfg.delegates.turn_timeout
        budget_seconds = self.budgets.seconds_left(d.task, d.profile_id, d.profile)
        if budget_seconds is not None and not over_budget:
            timeout = min(timeout, max(budget_seconds, 1.0))
        if isinstance(session, ApiSession):  # the hub runs the loop: it stops at the money budget too
            session.usd_left = None if over_budget else self.budgets.usd_left(d.task, d.profile_id, d.profile)
        started = time.monotonic()
        try:
            result = await session.prompt(prompt, timeout, lambda: self._waiting_for_user(d))
        except BaseException:  # the turn failed or was cancelled: count it all the same
            self.budgets.record(d.task, d.profile_id, d.profile, None, time.monotonic() - started)
            raise
        return result, self.budgets.record(d.task, d.profile_id, d.profile, result.usage, result.seconds)

    async def _next_reply(self, d: Delegation) -> str | None:
        """Wait, with the session open, for the driver's `reply`; None when the session closes."""
        d.open = True
        try:
            return await asyncio.wait_for(d.replies.get(), self.cfg.delegates.idle_timeout)
        except TimeoutError:  # a reply that came in just as the time ran out still counts
            return None if d.replies.empty() else d.replies.get_nowait()
        finally:
            d.open = False

    async def reply(self, did: str, text: str) -> None:
        """A follow-up turn for a delegation that is done with its session still open (R6.4)."""
        if did in self.running:
            raise DelegationError(f"{did} is still working: wait for its done event, then reply")
        d = self.finished.get(did)
        if d is None:
            raise DelegationError(f"no delegation {did!r}")
        if not d.open or d.undone:
            raise DelegationError(f"{did}'s session is closed (it ended, timed out, failed or was undone)")
        self._check_quotes("reply", text)
        busy = sorted(i for i, other in self.running.items() if other.overlaps(d))
        if busy:
            raise DelegationError(
                f"{', '.join(busy)} now write(s) where {did} does: reply after they're done"
            )
        reached = self.budgets.reached(d.task, d.profile_id, d.profile)
        if reached:
            raise DelegationError(f"a budget is used up: {'; '.join(reached)}; ask the user")
        # no await from the `open` check to here: the session can't close in between
        self.finished.pop(did, None)
        self.running[did] = d
        d.replies.put_nowait(text)

    def _blocking(self, d: Delegation) -> list[str]:
        order = list(self.running)
        earlier = order[: order.index(d.id)] if d.id in order else []
        return [
            i
            for i in earlier
            if self.running[i].overlaps(d)
            or self.budgets.shared(self.running[i].task, self.running[i].profile_id, d.task, d.profile_id)
        ]

    async def consult(
        self,
        task: str,
        profile: str,
        question: str,
        files: list[str],
        driver_model: str,
        group: str | None = None,
    ) -> dict[str, Any]:
        """Ask a profile's harness a general question, with no proxied tools: the question crosses with
        stand-ins, the answer comes back with real values mapped in, for the driver to apply locally
        (R2.3)."""
        p = self._check_profile(profile)
        await self.check_isolation(profile)
        if DATA_URI.search(question):
            raise DelegationError(
                "raw documents (images, PDFs, scans) are never sent: a consult takes text only"
            )
        self._check_quotes("question", question)
        attached = [self._context_file(raw) for raw in files]  # files go along by the rules of a read
        if len(question) + sum(len(a.text) for a in attached) > CONSULT_TOTAL_LIMIT:
            raise DelegationError(
                f"a consult is at most {CONSULT_TOTAL_LIMIT} characters: ask about less at once"
            )
        self._check_group(task, group, profile, p)
        reached = self.budgets.reached(task, profile, p)
        if reached:
            raise DelegationError(
                f"a budget is used up: {'; '.join(reached)}. Ask the user before consulting"
            )
        d = Delegation(
            f"c{self.history.next_number()}",
            task,
            profile,
            p,
            question,
            ResolvedScope.of(self.project, Scope()),
            driver_model,
        )

        def allowed(rel: str) -> bool:  # an "always" answer for reading it in this task
            return self.requests.covered(task, "read", rel, p.providers)

        for a in attached:
            if a.cls == "normal" and not a.lowered:  # a copy of a protected passage (D22a)
                self._check_quotes(f"file {a.rel}", a.text, allowed)
        question_out, _, sent = await asyncio.to_thread(self.standins.outgoing, question, "sensitive")
        files_out: list[tuple[_Attached, str]] = []
        for a in attached:
            out, _, more = await asyncio.to_thread(self.standins.outgoing, a.text, "sensitive", a.path)
            files_out.append((a, out))
            for kind, fakes in more.items():
                sent[kind] = [*sent.get(kind, []), *(f for f in fakes if f not in sent.get(kind, []))]
        prompt = question_out + "".join(f"\n\nFile {a.rel}:\n{out}" for a, out in files_out)
        unapproved = [a.rel for a in attached if a.cls == "sensitive" and not allowed(a.rel)]
        approved = self._asks() or any(a.cls == "sensitive" for a in attached)  # the user saw it (D22b)
        if self._asks() or unapproved:  # R2.7; a sensitive file's read (D22b)
            text = self._consult_text(profile, p, question_out, files_out, unapproved)
            rule = "mode ask" if self._asks() else "sensitive"
            if asked := self._consult_approval(task, profile, p, prompt, text, rule):
                return asked
        if group is not None:
            self.ledgers.join(task, group, d.id, p.providers)
        timeout = self.cfg.delegates.turn_timeout
        budget_seconds = self.budgets.seconds_left(task, profile, p)
        if budget_seconds is not None:
            timeout = min(timeout, max(budget_seconds, 1.0))
        work = Path(tempfile.mkdtemp(prefix=f"cutout-{d.id}-"))
        try:
            async with self._session(d, work, None, None) as session:
                self._crossing(d, "consult", prompt, sent=sent, approved=approved)
                result = await session.prompt(prompt, timeout)
        except Exception as e:
            if (resets := _limit_reset(e)) is not None:  # reported once, never retried (R4.5)
                raise DelegationError(
                    f"profile {profile!r} hit its usage limit; it resets: {resets}"
                ) from None
            raise
        finally:
            shutil.rmtree(work, ignore_errors=True)
        cost = self.budgets.record(task, profile, p, result.usage, result.seconds)
        if result.stop == "wrong_model":  # R4.7: the answer came from another model; it isn't used
            raise DelegationError(f"model check: {result.model_problem}")
        answer = await asyncio.to_thread(self.standins.map_back, result.message)
        return {
            "answer": answer,
            "stop": result.stop,
            "cost": cost,
            "disclosed": self.ledgers.disclosed(task),
            **({"model": result.models[-1]} if result.models else {}),
        }

    def _check_quotes(
        self, what: str, text: str, allowed: Callable[[str], bool] = lambda _rel: False
    ) -> None:
        """Refuse the driver's own words (or a file it sends) when they quote a protected file."""
        quote = self.quotes.find(text, allowed)
        if quote is not None:
            raise DelegationError(quote.refusal(what))

    def _context_file(self, raw: str) -> _Attached:
        """A project text file sent along with a consult, through the same rules as a read."""
        path = self.project / raw
        try:
            path = path.resolve()
            rel = path.relative_to(self.project).as_posix()
        except ValueError:
            raise DelegationError(f"{raw} is outside the project") from None
        cls, why = self.smap.class_of(rel)
        if rel == FILE_NAME or rel.startswith(f"{STATE_DIR}/") or cls == "secret":
            raise DelegationError(f"{raw} is secret: it can't go with a consult")
        if self.permissions.effect("read", rel) != "allow":
            raise DelegationError(f"the driver harness's own permissions don't allow reading {raw} freely")
        try:
            if path.stat().st_size > CONSULT_FILE_LIMIT:
                raise DelegationError(f"{raw} is over 200 kB: send less, or a summary")
            data = path.read_bytes()
        except OSError as e:
            raise DelegationError(f"can't read {raw}: {e.strerror}") from None
        text = data.decode("utf-8", errors="replace")
        if b"\0" in data[:8192] or DATA_URI.search(text):
            raise DelegationError(f"{raw} isn't text: raw documents (images, PDFs, scans) are never sent")
        return _Attached(rel, path, cls, why.startswith("lowered by"), text)

    def restore(self, raw: str) -> dict[str, Any]:
        """Map stand-ins back to real values in a file meant for the real person (R7.3); the file becomes
        `sensitive`, so no later delegate gets it as `normal` (R3.11). Logged."""
        path = (self.project / raw).resolve()
        if not path.is_relative_to(self.project):
            raise DelegationError(f"{raw} is outside the project")
        rel = path.relative_to(self.project).as_posix()
        if rel == FILE_NAME or rel.startswith(f"{STATE_DIR}/"):
            raise DelegationError(f"{raw} is Cutout's own config or state")
        if not path.is_file():
            raise DelegationError(f"{raw} isn't a file")
        text, count = self.standins.restore_text(path.read_text(errors="replace"))
        path.write_text(text)
        self.smap.classify([rel], "sensitive")
        self.log.write(kind="restore", path=rel, values=count, driver_model=self.current_model, text="")
        return {"restored": rel, "values": count, "class": "sensitive"}

    def run_offline(self, tool: str, args: list[str], read: list[str]) -> dict[str, Any]:
        """A cloud-built tool on private data, here: in the sandbox, no network, reading only `read` (R2.10).
        Its output stays on this machine (it goes to the driver), so it isn't a crossing."""
        paths = []
        for raw in read:
            path = (self.project / raw).resolve()
            rel = path.relative_to(self.project).as_posix() if path.is_relative_to(self.project) else None
            if rel is None:
                raise DelegationError(f"{raw} is outside the project")
            if rel == FILE_NAME or rel.startswith(f"{STATE_DIR}/") or self.smap.class_of(rel)[0] == "secret":
                raise DelegationError(f"{raw} is secret: a cloud-built tool doesn't get it")
            paths.append(path)
        try:
            found = self.tools.resolve(tool, self.standins.known())
        except ToolError as e:
            raise DelegationError(str(e)) from None
        binds = [(found.file.parent, "--ro-bind"), *((p, "--ro-bind") for p in paths)]
        base = self._policy(False)

        def policy(path: Path) -> str | None:  # the tool's own folder is in Cutout's state: let it see itself
            return None if path.is_relative_to(found.file.parent) else base(path)

        outcome = self.sandbox.run_argv(
            found.argv([str(a) for a in args]),
            binds,
            self.project,
            False,  # never any network
            self.cfg.sandbox.max_timeout,
            policy,
            self.project,
        )
        self.log.write(
            kind="run_offline",
            tool=found.name,
            exit_code=outcome.code,
            driver_model=self.current_model,
            text="",
        )
        return {"tool": found.name, "output": outcome.output, "exit_code": outcome.code, "scan": found.flags}

    async def check_isolation(self, profile: str) -> None:
        """Fail closed (R9.6): Docker works and the profile's image is there, checked off the event loop."""
        p = self.cfg.allowed_profiles().get(profile)
        if p is None or p.isolation != "container" or p.harness == "api":  # api: no container at all
            return
        hint = "build it first" if p.image else f"build it with `cutout images build {p.harness}`"
        try:
            await asyncio.to_thread(self.containers.check, self._image(p), hint)
        except ContainerError as e:
            raise DelegationError(str(e)) from e

    def precheck(self, profile: str, scope: Scope) -> None:
        """What `delegate` checks before anything starts (the driver's MCP servers included)."""
        ResolvedScope.of(self.project, scope)
        self._check_profile(profile)

    def _check_group(self, task: str, group: str | None, profile: str, p: Profile) -> None:
        """Independent parts of a task share no provider (R2.13); the hub checks, from the task's ledger."""
        if group is None:
            return
        for member, providers in self.ledgers.group(task, group).items():
            shared = sorted(set(p.providers) & set(providers))
            if shared:
                raise DelegationError(
                    f"group {group}: profile {profile!r} shares {', '.join(shared)} with {member}; "
                    "independent parts need profiles with no provider in common"
                )

    def _check_profile(self, profile: str) -> Profile:
        """The checks a delegation and a consult share: mode, profile, harness, the validated map."""
        if self.cfg.project.mode == "local-only":
            raise DelegationError("this project is local-only: nothing may be delegated")

        allowed = self.cfg.allowed_profiles()
        if profile not in allowed:
            raise DelegationError(f"profile {profile!r} isn't allowed here; allowed: {sorted(allowed)}")
        p = allowed[profile]
        try:
            if p.harness != "api":  # a direct-API profile has no harness: the hub drives the API itself
                adapters.for_profile(p)
        except ValueError:
            raise DelegationError(
                f"profile {profile!r} runs {p.harness}, whose adapter isn't available yet"
            ) from None
        if not self.smap.reviewed:
            raise DelegationError(
                "the user hasn't validated the sensitivity map yet: call `assess`, show the user its review, "
                "and pass the review to `approve`"
            )
        return allowed[profile]

    def _waiting_for_user(self, d: Delegation) -> bool:
        """The delegate's turn clock stops while it waits on the user or the driver."""
        return self.requests.has_pending(d.id) or any(did == d.id for did, _ in self.plugin_runs.values())

    def _return_scan(self, d: Delegation) -> list[str]:
        assert d.checkpoint is not None
        return return_scan(self.checkpoints.changes(d.checkpoint), self.standins.known())

    def _extend(self, d: Delegation, path: Path) -> None:
        """The user let the delegate write outside its write scope: checkpoint that path first."""
        if d.checkpoint is not None and not any(path.is_relative_to(w) for w in d.scope.write):
            self.checkpoints.extend(d.checkpoint, path)
            if path not in d.extra_writes:
                d.extra_writes.append(path)

    def _policy(self, network: bool, d: Delegation | None = None) -> Callable[[Path], str | None]:
        """What a command may see in its scope: masked when `secret`; when `sensitive` and the command has
        network (it could send the real thing), or runs for a delegation `d` whose task the user hasn't let
        read that file ("always"); or when the driver denies or asks before reading it. Read-only when the
        driver denies or asks before editing it (never more than the driver has). Without `d` (a tool run
        offline, here), sensitive files are seen."""

        def decide(path: Path) -> str | None:
            if not path.is_relative_to(self.project):
                return None
            rel = path.relative_to(self.project).as_posix()
            cls, _ = self.smap.class_of(rel)
            if cls == "secret" or (network and cls == "sensitive"):
                return "mask"
            if (
                cls == "sensitive"
                and d is not None
                and not self.requests.covered(d.task, "read", rel, d.profile.providers)
            ):
                return "mask"
            if self.permissions.effect("read", rel) != "allow":
                return "mask"
            if self.permissions.effect("edit", rel) != "allow":
                return "readonly"
            return None

        return decide

    def _secret(self, path: Path) -> bool:
        if not path.is_relative_to(self.project):
            return False
        return self.smap.class_of(path.relative_to(self.project).as_posix())[0] == "secret"

    @contextlib.asynccontextmanager
    async def _session(
        self, d: Delegation, work: Path, endpoint: McpEndpoint | None, port: int | None
    ) -> AsyncIterator[Session]:
        """The delegate's ACP session: in its container (R9.1), or as a local process for a `command` profile
        with `isolation = "none"` (tests). Its stderr goes to the delegate log in the project state."""
        p = d.profile
        log = self.project / STATE_DIR / "log" / "delegates" / f"{self.started}-{d.id}.log"
        if p.harness == "api":  # R11.1: the hub runs the loop; the model's only tools are the proxied ones
            async with open_api_session(p, endpoint, log) as api_session:
                yield api_session
            return
        harness = adapters.for_profile(p, transcripts=self.cfg.delegates.keep_transcripts)
        spec = SessionSpec.of(harness)
        kept = log.with_suffix(".transcript.jsonl") if self.cfg.delegates.keep_transcripts else None
        if p.isolation == "none":
            async with open_session(
                harness.argv, self._env(p, work), work, endpoint, log, spec=spec, transcript=kept
            ) as session:
                yield session
            return
        bridges = [Bridge.to_loopback("mcp", port)] if port is not None else []
        egress_port = next(p for p in EGRESS_PORTS if p != port)  # the MCP bridge keeps the hub's own port
        bridges.append(Bridge("egress", egress_port, self.egress.handle, proxy=True))  # R9.2
        async with (
            self.containers.launch(
                d.id, self._image(p), harness.argv, p.auth_env, bridges, harness.env
            ) as launch,
            open_session(
                launch.argv,
                launch.env,
                work,
                endpoint,
                log,
                session_cwd=CONTAINER_WORK,
                spec=spec,
                transcript=kept,
            ) as session,
        ):
            yield session

    @staticmethod
    def _image(p: Profile) -> str:
        """The profile's own image, or its harness's (a `command` profile in a container always names one)."""
        if p.image is not None:
            return p.image
        return images.tag(p.harness)

    @staticmethod
    def _env(profile: Profile, work: Path) -> dict[str, str]:
        """A scrubbed environment: the basics and the profile's own credential variable, nothing else."""
        home = work / "home"
        home.mkdir()
        env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": str(home), "LANG": "C.UTF-8"}
        if profile.auth_env in os.environ:
            env[profile.auth_env] = os.environ[profile.auth_env]
        return env


@dataclass
class _Attached:
    """A file sent with a consult."""

    rel: str
    path: Path
    cls: str
    lowered: bool  # `normal` because the user lowered it
    text: str


@dataclass
class _ConsultHold:
    request: str
    answer: asyncio.Future[str | None]
    at: float  # monotonic time it was asked


class _Asker:
    """A delegation's way to the user (see proxied_tools.Asker)."""

    def __init__(self, requests: Requests, d: Delegation, header: str) -> None:
        self.requests = requests
        self.d = d
        self.header = header

    def covered(self, tool: str, path: str) -> bool:
        return self.requests.covered(self.d.task, tool, path, self.d.profile.providers)

    async def ask(self, tool: str, path: str, why: str, reason: str, exposure: str) -> str | None:
        item = {"tool": tool, "path": path, "why": why, "reason": reason, "exposure": exposure}
        return await self.requests.hold(self.d.id, self.d.task, self.header, self.d.profile.providers, item)


# A provider's plan or usage limit, with when it resets: both must be there. A plain rate limit (429), a disk
# quota or a turn limit isn't one.
USAGE_LIMIT = re.compile(
    r"\b(?:usage|plan|weekly|daily|monthly|hourly|session|5-hour)\s+limit\b", re.IGNORECASE
)
RESETS = re.compile(r"\b(?:resets?\s+(?:at|in|on)\b|resets\b)\s*(.+?)\.?\s*$", re.IGNORECASE | re.MULTILINE)


LIMIT_KINDS = {"rate_limit", "billing_error", "account_on_hold"}  # Claude Code's adapter: no quota left


def _limit_reset(e: BaseException) -> str | None:
    """When a delegate's usage limit resets, if the error is one (any kind of delegate); else None. Errors
    raised inside a task group (the MCP client's) come wrapped: they're looked into."""
    if isinstance(e, BaseExceptionGroup):
        return next((r for sub in e.exceptions if (r := _limit_reset(sub)) is not None), None)
    if isinstance(e, UsageLimit):
        return str(e.resets)
    if isinstance(e, AcpRequestError):
        return _usage_limit(e)
    return None


def _usage_limit(e: AcpRequestError) -> str | None:
    """A provider usage limit in a delegate's error: when it resets ("unknown" if it doesn't say). None if it
    isn't one. Claude Code's adapter says so in the error's data (`errorKind`, `rateLimit.resetsAt` in Unix
    seconds); other harnesses only in the text."""
    data = e.data if isinstance(e.data, dict) else {}
    if data.get("errorKind") in LIMIT_KINDS:
        limit = data.get("rateLimit")
        at = limit.get("resetsAt") if isinstance(limit, dict) else None
        if isinstance(at, int | float) and at > 0:
            return datetime.fromtimestamp(at, UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        return "unknown"
    if data.get("errorKind"):  # the adapter named another kind of failure: not a limit
        return None
    message = str(e)
    if not (USAGE_LIMIT.search(message) or "insufficient_quota" in message):
        return None
    found = RESETS.search(message)
    when = found.group(1).strip().strip(".") if found else ""
    return when or "unknown"


class _Plugins:
    """The driver's plugin tools a delegation's scope names (see proxied_tools.PluginTools)."""

    def __init__(self, delegations: Delegations, d: Delegation) -> None:
        self.delegations = delegations
        self.d = d

    def offered(self) -> list[types.Tool]:
        listed = set(self.delegations.cfg.driver.plugin_tools)  # only what the user listed: fails closed
        found = []
        for tool in self.delegations.channel.tools:
            name = tool["name"]
            if name not in listed or name.startswith("cutout_"):
                continue
            if any(wildcard(p, name) for p in self.d.scope.scope.tools):
                given = tool.get("input")
                schema: dict[str, Any] = given if isinstance(given, dict) else {"type": "object"}
                found.append(
                    types.Tool(name=name, description=str(tool.get("description") or ""), input_schema=schema)
                )
        return found

    async def run(self, name: str, arguments: dict[str, Any]) -> str:
        return await self.delegations.plugin_run(self.d, name, arguments)
