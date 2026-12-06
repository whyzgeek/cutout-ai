"""A thin ACP client for one delegate: start it, open one session with the proxied-tools MCP server, prompt.

The hub is the ACP client. It advertises no file system or
terminal capability. A permission request is answered "allow once" only where the harness's adapter says so
(its calls to the hub's own tools, its web tools), and rejected otherwise; never "allow always". Where the
harness offers a model choice, the session selects the profile's model; where it reports the model of each
reply (Claude Code's raw SDK messages), a reply from any other model stops the turn at once (R4.7).
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import re
import subprocess
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

from acp import PROTOCOL_VERSION, spawn_agent_process
from acp import schema as s
from acp.exceptions import RequestError
from acp.interfaces import Client

INIT_TIMEOUT = 120.0
SESSION_TIMEOUT = 180.0
CANCEL_GRACE = 30.0
STOP_GRACE = 10.0
POLL = 0.25
STDERR_LIMIT = 10_000_000  # bytes of a delegate's stderr kept in its log


@dataclass(frozen=True)
class McpEndpoint:
    """An MCP server (streamable HTTP, bearer token) handed to the delegate's session."""

    name: str
    url: str
    token: str


class ModelError(RuntimeError):
    """The harness can't run, or didn't run, the profile's model (R4.7)."""


@dataclass(frozen=True)
class SessionSpec:
    """What the harness's adapter adds to the session (see adapters.Harness)."""

    meta: dict[str, Any] = field(default_factory=dict)  # extra fields of session/new
    allow: Callable[[str, str | None], bool] = lambda title, kind: False  # permission requests allowed once
    model: str | None = None  # select this model (the ACP `model` option) and check every reported one
    reports_model: bool = False
    helpers: tuple[str, ...] = ()  # models also accepted for the harness's own helper work (sub-agents)
    only_prefix: str | None = None  # every model the harness offers must start with this (one provider)

    @classmethod
    def of(cls, harness: Any) -> SessionSpec:
        """From a harness's adapter (adapters.Harness)."""
        return cls(
            harness.session,
            harness.allow,
            harness.model,
            harness.reports_model,
            harness.helpers,
            harness.only_prefix,
        )


@dataclass
class TurnResult:
    stop: str  # end_turn | cancelled | max_tokens | refusal | timeout | wrong_model | ...
    message: str  # the delegate's message text in this turn
    usage: dict[str, Any] | None = None
    seconds: float = 0.0  # time the turn ran, not counting time waiting for the user
    models: list[str] = field(default_factory=list)  # the models the harness reported in this turn
    list_cost_usd: float | None = None  # the harness's own cost figure (a list-price equivalent)
    model_problem: str | None = None  # why the model check stopped the turn (stop "wrong_model")


DATED = re.compile(r"-(\d{8}|\d{4}-\d{2}-\d{2})$")  # -20260101, or -2026-01-01 (OpenAI's form)


def same_model(reported: str, expected: str) -> bool:
    """A reported model id is the profile's model: the same id, or the same id with a date (`-20260101`)."""
    return reported == expected or (
        reported.startswith(expected) and bool(DATED.fullmatch(reported[len(expected) :]))
    )


@dataclass
class _Client(Client):
    spec: SessionSpec = field(default_factory=SessionSpec)
    note: Callable[[str], None] = lambda line: None  # the hub's own lines in the delegate log
    keep: Callable[[dict[str, Any]], None] = lambda record: None  # the delegate's transcript, if kept
    messages: list[str] = field(default_factory=list)
    models: list[str] = field(default_factory=list)  # every model the harness reported, in order
    wrong_model: str | None = None
    cost: float | None = None  # the last cumulative cost the harness reported
    tools: list[str] | None = None  # the harness's own tool list, if it reports one (Claude Code's init)
    mcp_servers: list[str] | None = None  # the MCP servers it says it has (Claude Code's init)

    async def session_update(self, session_id: str, update: Any, **kw: Any) -> None:
        if getattr(update, "session_update", "") == "agent_message_chunk":
            self.messages.append(getattr(getattr(update, "content", None), "text", "") or "")

    async def request_permission(self, session_id: str, tool_call: Any, options: list[Any], **kw: Any) -> Any:
        """Allow once what the adapter allows (the hub's own tools, the web tools); reject anything else.
        Never "allow always"."""
        title, kind = str(getattr(tool_call, "title", "") or ""), getattr(tool_call, "kind", None)
        want = "allow_once" if self.spec.allow(title, kind) and self.model_ok() is None else "reject_once"
        self.note(f"permission {want}: {title!r} ({kind})")
        choice = next((o for o in options if o.kind == want), None)
        if choice is None:
            return s.RequestPermissionResponse(outcome=s.DeniedOutcome(outcome="cancelled"))
        return s.RequestPermissionResponse(
            outcome=s.AllowedOutcome(outcome="selected", option_id=choice.option_id)
        )

    def on_connect(self, conn: Any) -> None:
        return None

    async def _unsupported(self, *a: Any, **kw: Any) -> Any:
        raise RequestError.method_not_found("not offered: use the cutout tools")

    read_text_file = write_text_file = _unsupported
    create_terminal = terminal_output = release_terminal = _unsupported
    wait_for_terminal_exit = kill_terminal = _unsupported
    create_elicitation = complete_elicitation = mcp_message = _unsupported

    async def auth_status_update(self, *a: Any, **kw: Any) -> None:
        return None

    async def ext_notification(self, method: str, params: dict[str, Any]) -> None:
        """Claude Code's raw SDK messages: the model before the first turn and on every reply; the cost."""
        if method.lstrip("_") != "claude/sdkMessage":
            return
        m = params.get("message") or {}
        self.keep(m)
        if m.get("type") == "system" and m.get("subtype") == "init":
            self.note(f"harness init: model {m.get('model')}, tools {m.get('tools')}")
            if isinstance(m.get("tools"), list):
                self.tools = [str(t) for t in m["tools"]]
            if isinstance(m.get("mcp_servers"), list):
                self.mcp_servers = [
                    str(s.get("name") if isinstance(s, dict) else s) for s in m["mcp_servers"]
                ]
            self._reported(m.get("model"), helper=False)
        elif m.get("type") == "assistant":  # a sub-agent's reply may come from the helper model
            self._reported((m.get("message") or {}).get("model"), helper=bool(m.get("parent_tool_use_id")))
        elif m.get("type") == "result":
            if isinstance(m.get("total_cost_usd"), int | float):
                self.cost = float(m["total_cost_usd"])
            used = sorted(m.get("modelUsage") or {})
            self.note(f"harness result: models used {used}, cost so far {m.get('total_cost_usd')}")
            for model in used:  # every model the turn used, helper work included
                self._reported(model, helper=True, record=False)

    def _reported(self, model: Any, helper: bool, record: bool = True) -> None:
        if not isinstance(model, str) or not model:
            return
        if record and not helper:
            self.models.append(model)
        expected = self.spec.model
        if not self.spec.reports_model or expected is None:
            return
        accepted = [expected, *self.spec.helpers] if helper else [expected]
        if not any(same_model(model, a) for a in accepted):
            self.wrong_model = self.wrong_model or model

    def model_ok(self) -> str | None:
        """Why the harness's calls can't be trusted to come from the profile's model, or None. A harness that
        reports its model must have reported it (Claude Code: before its first reply), and only that one."""
        if self.wrong_model:
            return f"the harness reported {self.wrong_model}, the profile names {self.spec.model}"
        if self.spec.reports_model and self.spec.model and not self.models:
            return "the harness hasn't reported its model yet"
        return None

    async def ext_method(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        return {}


class ModelGate(Protocol):
    def model_ok(self) -> str | None: ...


class Session(Protocol):
    """A delegate's session: a harness over ACP, or the hub's own loop over a model's API."""

    @property
    def client(self) -> ModelGate: ...

    async def prompt(self, text: str, timeout: float, paused: Callable[[], bool] = ...) -> TurnResult: ...


class DelegateSession:
    def __init__(self, conn: Any, session_id: str, client: _Client) -> None:
        self.conn = conn
        self.session_id = session_id
        self.client = client

    async def select_model(self, options: list[Any], model: str) -> None:
        """Set the ACP `model` option to the profile's model: its exact id, or the harness's alias that names
        it (e.g. `haiku` for claude-haiku-5-5). `default` never counts: it doesn't say which model runs."""
        spec = self.client.spec
        option = next((o for o in options if getattr(o, "id", None) == "model"), None)
        values = [str(getattr(v, "value", "")) for v in (getattr(option, "options", None) or [])]
        self.client.note(f"models offered: {values}")
        if model == "default" or (spec.reports_model and "-" not in model):
            raise ModelError(
                f"name the model's full id in the profile, not {model!r}: an alias doesn't say which"
            )
        if spec.only_prefix and any(not v.startswith(spec.only_prefix) for v in values):
            others = [v for v in values if not v.startswith(spec.only_prefix)]
            raise ModelError(f"the harness offers models outside the profile's provider: {others[:5]}")
        parts = set(model.split("-"))
        chosen = next((v for v in values if v == model), None) or next(
            (v for v in values if v != "default" and v in parts), None
        )
        if chosen is None:
            raise ModelError(f"the harness offers no model matching {model!r} (it offers: {values})")
        answer = await asyncio.wait_for(
            self.conn.set_config_option(config_id="model", session_id=self.session_id, value=chosen),
            SESSION_TIMEOUT,
        )
        now = next(
            (o for o in (getattr(answer, "config_options", None) or []) if getattr(o, "id", None) == "model"),
            None,
        )
        if now is not None and getattr(now, "current_value", chosen) != chosen:
            raise ModelError(f"the harness didn't switch to {chosen!r} (it runs {now.current_value!r})")
        self.client.note(f"model selected: {chosen} for {model}")

    async def prompt(
        self, text: str, timeout: float, paused: Callable[[], bool] = lambda: False
    ) -> TurnResult:
        """One turn. Time while `paused()` (the user deciding a request) doesn't count against `timeout`."""
        start, seen = len(self.client.messages), len(self.client.models)
        if self.client.wrong_model:  # reported after the last turn: nothing more is sent
            return self._result("wrong_model", start, seen, None, 0.0)
        self.client.keep({"type": "cutout_prompt", "text": text})
        task = asyncio.ensure_future(
            self.conn.prompt(session_id=self.session_id, prompt=[s.TextContentBlock(type="text", text=text)])
        )
        loop = asyncio.get_running_loop()
        deadline = last = loop.time()
        deadline += timeout
        active = 0.0
        try:
            while True:
                done, _ = await asyncio.wait({task}, timeout=POLL)
                now = loop.time()
                if paused():
                    deadline += now - last
                else:
                    active += now - last
                last = now
                if done:
                    resp = task.result()
                    break
                stop = "wrong_model" if self.client.wrong_model else "timeout" if now >= deadline else None
                if stop is not None:  # a reply from another model is stopped at once (R4.7)
                    with contextlib.suppress(Exception):
                        await asyncio.wait_for(self.conn.cancel(session_id=self.session_id), CANCEL_GRACE)
                    task.cancel()
                    await asyncio.wait({task}, timeout=CANCEL_GRACE)  # never swallows our own cancellation
                    return self._result(stop, start, seen, None, active)
        except asyncio.CancelledError:
            task.cancel()
            raise
        usage = resp.usage.model_dump(exclude_none=True) if getattr(resp, "usage", None) else None
        if self.client.model_ok() is not None and not self.client.wrong_model:  # said nothing about its model
            self.client.wrong_model = "no model at all"
        stop = "wrong_model" if self.client.wrong_model else str(resp.stop_reason)
        return self._result(stop, start, seen, usage, active)

    def _result(
        self, stop: str, start: int, seen: int, usage: dict[str, Any] | None, active: float
    ) -> TurnResult:
        return TurnResult(
            stop,
            "".join(self.client.messages[start:]),
            usage,
            round(active, 1),
            self.client.models[seen:],
            self.client.cost,
            self.client.model_ok() if stop == "wrong_model" else None,
        )


@contextlib.asynccontextmanager
async def open_session(
    argv: list[str],
    env: dict[str, str],
    cwd: Path,
    server: McpEndpoint | None,
    stderr: Path | None = None,
    session_cwd: str | None = None,
    spec: SessionSpec | None = None,
    transcript: Path | None = None,
) -> AsyncIterator[DelegateSession]:
    """Start the delegate process and one session; stop and reap the process on the way out. The delegate's
    stderr goes to `stderr` (the hub's delegate log, capped at STDERR_LIMIT bytes), or nowhere. `session_cwd`:
    the folder the session works in, when it isn't `cwd` (in a container). `transcript`: where to keep each
    prompt and every raw message the harness reports (JSON lines, mode 600), or None."""
    spec = spec or SessionSpec()
    client = _Client(spec=spec, note=_noter(stderr), keep=_keeper(transcript))
    async with spawn_agent_process(
        client,
        argv[0],
        *argv[1:],
        env=env,
        cwd=str(cwd),
        transport_kwargs={"stderr": subprocess.DEVNULL if stderr is None else subprocess.PIPE},
        use_unstable_protocol=True,  # route unstable notifications to the no-op handlers
    ) as (conn, proc):
        keep = None if stderr is None else asyncio.ensure_future(_keep_stderr(proc.stderr, stderr))
        try:
            await asyncio.wait_for(
                conn.initialize(
                    protocol_version=PROTOCOL_VERSION, client_capabilities=s.ClientCapabilities()
                ),
                INIT_TIMEOUT,
            )
            mcp: list[s.HttpMcpServer | s.SseMcpServer | s.AcpMcpServer | s.McpServerStdio] = [
                s.HttpMcpServer(
                    type="http",
                    name=server.name,
                    url=server.url,
                    headers=[s.HttpHeader(name="Authorization", value=f"Bearer {server.token}")],
                )
                for server in ([server] if server is not None else [])  # a consult gets no tools at all
            ]
            sess = await asyncio.wait_for(
                conn.new_session(cwd=session_cwd or str(cwd), mcp_servers=mcp, **spec.meta), SESSION_TIMEOUT
            )
            session = DelegateSession(conn, sess.session_id, client)
            if spec.model is not None:
                await session.select_model(list(getattr(sess, "config_options", None) or []), spec.model)
            yield session
        finally:
            await _stop(proc)
            if keep is not None:
                with contextlib.suppress(Exception):
                    await asyncio.wait_for(keep, STOP_GRACE)
                keep.cancel()


def _noter(path: Path | None) -> Callable[[str], None]:
    """The hub's own lines in the delegate log (permission answers, the models reported)."""

    def note(line: str) -> None:
        if path is None:
            return
        with contextlib.suppress(OSError):
            path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            with open(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600), "a") as log:
                log.write(f"cutout: {line[:2000]}\n")

    return note


def _keeper(path: Path | None) -> Callable[[dict[str, Any]], None]:
    """The delegate's transcript: one JSON line per prompt or raw message."""

    def keep(record: dict[str, Any]) -> None:
        if path is None:
            return
        with contextlib.suppress(OSError):
            path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            with open(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600), "a") as out:
                out.write(json.dumps(record) + "\n")

    return keep


async def _keep_stderr(stream: asyncio.StreamReader | None, path: Path) -> None:
    """Copy the delegate's stderr to its log (mode 600), up to STDERR_LIMIT bytes; the rest is read and
    dropped, so a chatty or hostile delegate can't fill the disk."""
    if stream is None:
        return
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    written = 0
    log = None
    with contextlib.suppress(OSError):
        log = open(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600), "ab")  # noqa: SIM115
    try:
        while chunk := await stream.read(65536):  # always drained, so the delegate never blocks on it
            if log is not None and written < STDERR_LIMIT:
                try:
                    log.write(chunk[: STDERR_LIMIT - written])
                    log.flush()
                except OSError:  # e.g. the disk is full: stop keeping, keep draining
                    log = None
                written += len(chunk)
    finally:
        if log is not None:
            log.close()


async def _stop(proc: Any) -> None:
    """Terminate the delegate (also on cancellation) and reap it."""
    if proc.returncode is not None:
        return
    with contextlib.suppress(ProcessLookupError):
        proc.terminate()
    try:
        await asyncio.shield(asyncio.wait_for(proc.wait(), STOP_GRACE))
    except (TimeoutError, asyncio.CancelledError):
        with contextlib.suppress(ProcessLookupError):
            proc.kill()
        with contextlib.suppress(Exception):
            await asyncio.shield(asyncio.wait_for(proc.wait(), STOP_GRACE))
