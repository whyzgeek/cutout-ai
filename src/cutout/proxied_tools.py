"""The proxied-tools channel: one MCP endpoint per delegation, reached only with its token (R9.3).

The delegate's file access goes through here and nowhere else. Every result that goes back to the delegate
is a crossing, logged before it leaves.
"""

from __future__ import annotations

import asyncio
import contextlib
import contextvars
import hmac
import logging
import secrets
from collections import Counter
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any, Literal, Protocol

import uvicorn
from mcp import types
from mcp.server.lowlevel import Server
from mcp.server.mcpserver.exceptions import ToolError

from cutout.executors.mcp_relay import Relays
from cutout.executors.sandbox import Outcome, SandboxError
from cutout.permissions import wildcard
from cutout.pipeline import Checked, Pipeline
from cutout.quotes import QuoteCheck
from cutout.runs import RunRefused
from cutout.standins import StandIns

logging.getLogger("mcp").setLevel(logging.WARNING)
START_TIMEOUT = 10.0
STOP_TIMEOUT = 10.0
MAX_READ = 200_000  # characters of one file returned at once
MAX_PATH_ARG = 4_096  # longer arguments of an MCP or plugin tool aren't taken for file names
# this call (each MCP call runs in its own context): the user approved it, or what it returns
_APPROVED: contextvars.ContextVar[bool] = contextvars.ContextVar("approved", default=False)
PREVIEW_CHARS = 1_500  # of a sensitive file, as it would cross, shown to the user before they approve a read

Crossing = Callable[[str, str, dict[str, Any]], None]  # (kind, text that leaves, details)


class Asker(Protocol):
    """Asks the user about a call (a request), or says an earlier "always" answer covers it."""

    def covered(self, tool: str, path: str) -> bool: ...

    async def ask(self, tool: str, path: str, why: str, reason: str, exposure: str) -> str | None:
        """None when the user approves; otherwise the refusal text."""
        ...


class PluginTools(Protocol):
    """The driver's plugin tools this delegation may use, run through the driver (the slow path, D17)."""

    def offered(self) -> list[types.Tool]: ...

    async def run(self, name: str, arguments: dict[str, Any]) -> str: ...


class ProxiedTools:
    def __init__(
        self,
        pipeline: Pipeline,
        standins: StandIns,
        extend: Callable[[Path], None],
        run_command: Callable[[str, Path, float], Outcome],
        max_timeout: float,
        crossing: Crossing,
        asker: Asker,
        providers: str,
        relay: Relays,
        relay_servers: list[str],
        plugins: PluginTools,
        quotes: QuoteCheck,
        descriptions: dict[str, str],
        ready: Callable[[], str | None] = lambda: None,
    ) -> None:
        self.builtin = builtin_tools(descriptions)  # read, write, bash, described as the prompt files say
        self.quotes = quotes  # passages of protected files copied into `normal` ones
        self.ready = ready  # why calls can't run now (the model check, R4.7), or None
        self.plugins = plugins
        self.relay = relay  # the driver's own MCP servers
        self.relay_servers = relay_servers  # the ones this delegation's scope names
        self.pipeline = pipeline
        self.extend = extend  # checkpoint a write outside the write scope before it happens
        self.run_command = run_command  # (command, working folder, timeout in seconds) in the sandbox
        self.max_timeout = max_timeout
        self.standins = standins
        self.crossing = crossing
        self.asker = asker
        self.providers = providers
        self.token = secrets.token_urlsafe(32)
        self.wrote: list[str] = []
        self.approved: set[str] = set()  # sensitive files the user let this delegation read ("once")
        self.flags: Counter[str] = Counter()
        self.port = 0
        self._server: uvicorn.Server | None = None
        self._task: asyncio.Task[None] | None = None

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}/mcp"

    def _out(
        self,
        tool: str,
        text: str,
        flags: dict[str, int] | None = None,
        sent: dict[str, list[str]] | None = None,
    ) -> str:
        self.flags.update(flags or {})  # reported to the driver with `done` (R5.6)
        details: dict[str, Any] = {"tool": tool}
        if _APPROVED.get():
            details["approved"] = True
        if flags:
            details["flags"] = flags
        if sent:
            details["sent"] = sent
        self.crossing("tool_result", text, details)
        return text

    def _refuse(self, tool: str, shown: str, text: str, rule: str) -> ToolError:
        self.crossing("refusal", text, {"tool": tool, "path": shown, "rule": rule})
        return ToolError(text)

    async def _checked(self, tool: Literal["read", "write"], raw: str, reason: str) -> Checked:
        checked = self.pipeline.check(tool, raw)
        if checked.refusal:
            raise self._refuse(tool, checked.shown, checked.refusal.text, checked.refusal.rule)
        if checked.ask and not self._covered(tool, checked.shown):
            if tool == "read" and checked.cls == "sensitive":
                exposure = await asyncio.to_thread(self._sensitive_exposure, checked)
            elif tool == "read":
                exposure = f"the content of {checked.shown} ({checked.cls}) goes to {self.providers}."
            else:
                exposure = f"the delegate may change {checked.shown}."
            refusal = await self._ask(tool, checked.shown, checked.ask, reason.strip()[:300], exposure)
            if refusal is not None:
                raise self._refuse(tool, checked.shown, refusal, "user")
            again = self.pipeline.check(tool, raw)  # the user took time: classes or the path may have changed
            if again.refusal:
                raise self._refuse(tool, again.shown, again.refusal.text, again.refusal.rule)
            if again.path != checked.path:
                text = f"refused: {raw} points somewhere else now than when the user approved it"
                raise self._refuse(tool, again.shown, text, "changed")
            if tool == "read" and again.cls == "sensitive":
                self.approved.add(again.shown)
            return again
        return checked

    def _covered(self, kind: str, what: str) -> bool:
        """Whether the user's earlier "always" covers this call, which needs them; if so, also marks the call
        approved (what it returns crosses as approved)."""
        if self.asker.covered(kind, what):
            _APPROVED.set(True)
            return True
        return False

    async def _ask(self, kind: str, what: str, why: str, reason: str, exposure: str) -> str | None:
        """The user's answer to this call: a refusal, or None (approved: it crosses as approved)."""
        refusal = await self.asker.ask(kind, what, why, reason, exposure)
        if refusal is None:
            _APPROVED.set(True)
        return refusal

    def _not_allowed(self, rel: str) -> bool:
        """The quote check skips these files: to find passages only of the files the user let it read."""
        return not self._allowed(rel)

    def _allowed(self, rel: str) -> bool:
        """A protected file the user let this delegation read: its passages may be in what it sees."""
        return rel in self.approved or self.asker.covered("read", rel)

    async def _no_quotes(self, tool: str, shown: str, text: str, what: str) -> None:
        """Refuse a result that copies a passage of a protected file the user hasn't let this delegation read
        (D22a); where it's from stays here too."""
        quote = await asyncio.to_thread(self.quotes.find, text, self._allowed)
        if quote is not None:
            text = f"{what} copies a passage of a protected file, so it isn't passed on"
            raise self._refuse(tool, shown, text, f"quotes {quote.file}")
        if await asyncio.to_thread(self.quotes.find, text, self._not_allowed):
            _APPROVED.set(True)  # it carries a file the user let this delegation read: it crosses as approved

    async def _file_arguments(self, name: str, args: dict[str, Any], reason: str) -> None:
        """An MCP or plugin tool's arguments that name a project file or folder: the checks of a read of it
        (scope, secret, the driver's rules, a sensitive file's approval), so a tool can't read for the
        delegate what its own `read` couldn't."""
        root = self.pipeline.scope.root
        for value in _strings(args):
            if len(value) > MAX_PATH_ARG or "\n" in value or not value.strip():
                continue
            try:
                path = self.pipeline.scope.path(value)
                if not path.is_relative_to(root) or not path.exists():
                    continue
            except (OSError, ValueError):
                continue
            await self._checked("read", value, reason or f"an argument of {name}")

    def _sensitive_exposure(self, checked: Checked) -> str:
        """What a read of a sensitive file would send, for the user to judge: its start, as it would cross."""
        try:
            text = checked.path.read_text(errors="replace")
        except OSError:
            text = ""
        shown, _, _ = self.standins.outgoing(text, "sensitive", checked.path)
        return (
            f"the content of {checked.shown} goes to {self.providers}. Only the values the detectors know "
            f"are replaced by stand-ins; every other word crosses as it is. It would begin:\n{preview(shown)}"
        )

    async def _checked_command(self, command: str, workdir: str, reason: str) -> Checked:
        checked = self.pipeline.check_command(command, workdir)
        if checked.refusal:
            raise self._refuse("bash", command, checked.refusal.text, checked.refusal.rule)
        if checked.ask and not self._covered("run", command):
            net = "on" if self.pipeline.scope.scope.network else "off"
            exposure = f"it runs in the sandbox (network {net}) and its output goes to {self.providers}."
            refusal = await self._ask("run", command, checked.ask, reason.strip()[:300], exposure)
            if refusal is not None:
                raise self._refuse("bash", command, refusal, "user")
            again = self.pipeline.check_command(command, workdir)
            if again.refusal:
                raise self._refuse("bash", command, again.refusal.text, again.refusal.rule)
            return again
        return checked

    # ------------------------------------------------------------ the tools
    async def _read(self, filePath: str, reason: str = "") -> str:  # the driver harness's own names (R5.1)
        filePath = await asyncio.to_thread(
            self.standins.map_back, str(filePath)
        )  # execution arguments (§4.4)
        checked = await self._checked("read", filePath, reason)
        try:
            text = checked.path.read_text(errors="replace")
        except OSError as e:
            raise self._refuse(
                "read", checked.shown, f"can't read {filePath}: {e.strerror}", "error"
            ) from None
        if checked.cls == "normal" and not checked.lowered:
            await self._no_quotes("read", checked.shown, text, checked.shown)
        text, flags, sent = await asyncio.to_thread(
            self.standins.outgoing, text, checked.cls, checked.path, checked.lowered
        )
        if len(text) > MAX_READ:
            text = text[:MAX_READ] + f"\n[cut at {MAX_READ} characters]"
        return self._out("read", text, flags, sent)

    async def _write(self, filePath: str, content: str, reason: str = "") -> str:
        filePath = await asyncio.to_thread(
            self.standins.map_back, str(filePath)
        )  # the content keeps its fakes
        checked = await self._checked("write", filePath, reason)
        path, shown = checked.path, checked.shown
        await asyncio.to_thread(self.extend, path)
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content)
        except OSError as e:
            raise self._refuse("write", shown, f"can't write {filePath}: {e.strerror}", "error") from None
        if shown not in self.wrote:
            self.wrote.append(shown)
        return self._out("write", f"wrote {shown}")

    async def _bash(
        self,
        command: str,
        description: str = "",
        timeout: float | None = None,
        workdir: str = ".",
        reason: str = "",
    ) -> str:
        checked = await self._checked_command(str(command), str(workdir), str(reason))
        limit = max(1.0, min(float(timeout or 120_000) / 1000, self.max_timeout))
        real = await asyncio.to_thread(
            self.standins.map_back, command
        )  # placeholders: real only in here (R5.10)
        try:
            outcome = await asyncio.to_thread(self.run_command, real, checked.path, limit)
        except SandboxError as e:
            raise self._refuse("bash", command, f"refused: {e}", "no sandbox") from None
        if outcome.code is None:
            text = f"{outcome.output}\ntimed out after {limit:g} s"
        else:
            text = f"{outcome.output}\nexit code {outcome.code}"
        await self._no_quotes("bash", command, text, "the command's output")
        text, flags, sent = await asyncio.to_thread(self.standins.outgoing, text, "sensitive")
        return self._out("bash", text, flags, sent)

    async def _relayed(self, name: str, args: dict[str, Any], reason: str) -> str:
        """A tool of the driver's own MCP servers: its rules, then the scope, then the call with stand-ins
        mapped back in its arguments, and its result through the stand-in pass."""
        found = self.relay.owner(name, self.relay_servers)
        if found is None:
            raise self._refuse(name, name, f"refused: there's no tool {name!r} here", "unknown")
        effect = self.pipeline.permissions.effect(name, "*")
        if effect == "deny":
            raise self._refuse(
                name, name, f"refused: the driver harness's own permissions deny {name}", "driver deny"
            )
        in_scope = any(wildcard(p, name) for p in self.pipeline.scope.scope.tools)
        if (not in_scope or effect == "ask") and not self._covered("use", name):
            exposure = f"the tool runs on this machine and its result goes to {self.providers}."
            why = "scope" if not in_scope else "driver ask"
            refusal = await self._ask("use", name, why, reason.strip()[:300], exposure)
            if refusal is not None:
                raise self._refuse(name, name, refusal, "user")
        server, tool = found
        real_args = await asyncio.to_thread(self.standins.map_back, args)
        await self._file_arguments(name, real_args, reason)
        try:
            result = await self.relay.call(server, tool, real_args)
        except Exception as e:
            failure, _, _ = await asyncio.to_thread(  # it may echo the real arguments
                self.standins.outgoing, f"the tool failed: {type(e).__name__}: {e}"[:300], "sensitive"
            )
            raise self._refuse(name, name, failure, "error") from None
        text = "".join(c.text for c in result.content if isinstance(c, types.TextContent))
        await self._no_quotes(name, name, text, f"{name}'s result")
        text, flags, sent = await asyncio.to_thread(self.standins.outgoing, text, "sensitive")
        if result.is_error:
            raise self._refuse(name, name, text, "tool error")
        return self._out(name, text, flags, sent)

    async def _plugin(self, name: str, args: dict[str, Any], reason: str) -> str:
        """A plugin tool of the driver: its rules, then the driver runs it; the output the plugin reported
        from the real run goes through the stand-in pass."""
        effect = self.pipeline.permissions.effect(name, "*")
        if effect == "deny":
            text = f"refused: the driver harness's own permissions deny {name}"
            raise self._refuse(name, name, text, "driver deny")
        if effect == "ask" and not self._covered("use", name):
            exposure = f"the tool runs on this machine and its result goes to {self.providers}."
            refusal = await self._ask("use", name, "driver ask", reason.strip()[:300], exposure)
            if refusal is not None:
                raise self._refuse(name, name, refusal, "user")
        real_args = await asyncio.to_thread(self.standins.map_back, args)
        await self._file_arguments(name, real_args, reason)
        try:
            output = await self.plugins.run(name, real_args)
        except RunRefused as e:  # the driver didn't or couldn't run it
            raise self._refuse(name, name, str(e), "driver") from None
        await self._no_quotes(name, name, output, f"{name}'s result")
        text, flags, sent = await asyncio.to_thread(self.standins.outgoing, output, "sensitive")
        return self._out(name, text, flags, sent)

    def _app(self) -> Any:
        builtin: dict[str, Callable[..., Awaitable[str]]] = {
            "read": self._read,
            "write": self._write,
            "bash": self._bash,
        }

        async def list_tools(_ctx: Any, _params: Any) -> types.ListToolsResult:
            relayed = self.relay.tools(self.relay_servers)
            return types.ListToolsResult(tools=[*self.builtin, *relayed, *self.plugins.offered()])

        async def call_tool(_ctx: Any, params: types.CallToolRequestParams) -> types.CallToolResult:
            _APPROVED.set(False)
            args = dict(params.arguments or {})
            if (not_ready := self.ready()) is not None:
                return types.CallToolResult(
                    content=[types.TextContent(type="text", text=f"refused: {not_ready}")], is_error=True
                )
            try:
                if params.name in builtin:
                    text = await builtin[params.name](**args)
                elif plugin := next((t for t in self.plugins.offered() if t.name == params.name), None):
                    takes_reason = "reason" in plugin.input_schema.get("properties", {})
                    reason = "" if takes_reason else str(args.pop("reason", ""))
                    text = await self._plugin(params.name, args, reason)
                else:
                    schema = next(
                        (
                            t.input_schema
                            for t in self.relay.tools(self.relay_servers)
                            if t.name == params.name
                        ),
                        {},
                    )
                    takes_reason = "reason" in schema.get("properties", {})
                    reason = "" if takes_reason else str(args.pop("reason", ""))
                    text = await self._relayed(params.name, args, reason)
            except ToolError as e:
                return _error(str(e))
            except TypeError:  # arguments that don't fit the schema
                return _error(f"bad arguments for {params.name}: check its schema")
            except Exception:  # a failure in the hub: logged here, its text kept from crossing
                logging.getLogger("cutout").exception("proxied tool %s failed", params.name)
                self.crossing(
                    "refusal", "the hub failed on this call", {"tool": params.name, "rule": "error"}
                )
                return _error("the hub failed on this call; try again or tell the user")
            return types.CallToolResult(content=[types.TextContent(type="text", text=text)])

        server: Server[Any] = Server("cutout", on_list_tools=list_tools, on_call_tool=call_tool)
        return tokened_app(server, self.token)

    async def start(self) -> None:
        config = uvicorn.Config(self._app(), host="127.0.0.1", port=0, log_level="warning", lifespan="on")
        self._server = uvicorn.Server(config)
        self._task = asyncio.create_task(self._server.serve())
        async with asyncio.timeout(START_TIMEOUT):
            while not self._server.started:
                if self._task.done():
                    self._task.result()
                    raise RuntimeError("the proxied-tools endpoint stopped while starting")
                await asyncio.sleep(0.02)
        self.port = self._server.servers[0].sockets[0].getsockname()[1]

    async def stop(self) -> None:
        if self._server and self._task:
            self._server.should_exit = True
            with contextlib.suppress(Exception):
                await asyncio.wait_for(self._task, STOP_TIMEOUT)


def tokened_app(server: Server[Any], token: str) -> Any:
    """An MCP server as an HTTP app that answers only requests carrying its token (R9.3)."""
    app = server.streamable_http_app(stateless_http=True, json_response=True)
    expected = f"Bearer {token}".encode()

    async def guarded(scope: Any, receive: Any, send: Any) -> None:
        if scope["type"] == "http":
            auth = dict(scope.get("headers") or []).get(b"authorization", b"")
            if not hmac.compare_digest(auth, expected):
                await send({"type": "http.response.start", "status": 401, "headers": []})
                await send({"type": "http.response.body", "body": b"unauthorized"})
                return
        await app(scope, receive, send)

    return guarded


def preview(text: str) -> str:
    """The start of a text, for the user to judge before approving that it crosses."""
    if len(text) <= PREVIEW_CHARS:
        return text
    return f"{text[:PREVIEW_CHARS]}\n[... {len(text) - PREVIEW_CHARS} more characters]"


def _strings(value: Any) -> list[str]:
    """Every string in a tool's arguments, nested ones too."""
    if isinstance(value, str):
        return [value]
    if isinstance(value, dict):
        return [s for v in value.values() for s in _strings(v)]
    if isinstance(value, list):
        return [s for v in value for s in _strings(v)]
    return []


def _error(text: str) -> types.CallToolResult:
    return types.CallToolResult(content=[types.TextContent(type="text", text=text)], is_error=True)


def _schema(required: dict[str, str], optional: dict[str, str]) -> dict[str, Any]:
    props = {k: {"type": t} for k, t in {**required, **optional}.items()}
    return {"type": "object", "properties": props, "required": list(required)}


def builtin_tools(descriptions: dict[str, str]) -> list[types.Tool]:
    """The tools every delegate gets; their descriptions come from prompts/delegate-tools.md."""
    reason = {"reason": "string"}
    schemas = {
        "read": _schema({"filePath": "string"}, reason),
        "write": _schema({"filePath": "string", "content": "string"}, reason),
        "bash": _schema(
            {"command": "string"},
            {"description": "string", "timeout": "number", "workdir": "string", **reason},
        ),
    }
    return [types.Tool(name=n, description=descriptions[n], input_schema=s) for n, s in schemas.items()]
