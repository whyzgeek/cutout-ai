"""Direct-API profiles (R11.1): the hub runs the agent loop itself against a cloud model's API.

There is no harness and no container: the model's only tools are the delegation's proxied tools, which the hub
calls over the same tokened MCP endpoint a harness would use, so every call goes through the same check
sequence, stand-ins, crossing log, ledger and budgets. A consult sends no proxied tools.

- `api = "anthropic"`: Anthropic's Messages API through the official SDK, streamed (long inputs and
  outputs). The profile may allow Anthropic's own server tools (`web_search`, `web_fetch`): they run at
  Anthropic, not on this machine; each use is noted in the delegate log and counted in the usage. No
  server-side model fallback: a reply from another model would defeat the model check.
- `api = "openai"`: an OpenAI-compatible chat-completions API at the profile's `base_url`.

A reply cut off by its token limit, or refused, never runs its tool calls; nor do calls whose arguments aren't
a JSON object. Each reply names its model; any other model than the profile's stops the turn before its calls
run (R4.7, per reply). Cost is each reply's usage priced from the profile's rates, and the turn stops when
the money budget left runs out (R4.4). A usage limit (HTTP 429, no quota) is reported with its reset time
and never retried (R4.5). The key is read from the profile's variable when the session starts and goes only
to that API. Time waiting for the user doesn't count against the turn's timeout; everything else does.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx2
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

from cutout.config import Profile
from cutout.delegates.acp import POLL, McpEndpoint, TurnResult, same_model
from cutout.runs import UsageLimit

MAX_TOKENS = 64000  # per reply (streamed)
MAX_ROUNDS = 100  # model calls in one turn
SETUP_TIMEOUT = 60.0  # connecting to the hub's tools, listing them
SERVER_TOOLS = {
    "web_search": {"type": "web_search_20260209", "name": "web_search"},
    "web_fetch": {"type": "web_fetch_20260209", "name": "web_fetch"},
}
Call = tuple[str, str, dict[str, Any] | None]  # (call id, tool name, arguments; None: not a JSON object)


@dataclass
class Reply:
    model: str
    text: str
    calls: list[Call]
    stop: str  # end | tools | pause | cut (token limit) | refusal
    usage: dict[str, int]


@dataclass
class ApiSession:
    """A conversation with the profile's model, driven by the hub. It is its own `client`: it answers the
    model check, as a harness session's client does."""

    profile: Profile
    provider: _Provider
    tools: _Tools | None
    note: Callable[[str], None]
    usd_left: float | None = None  # the money budget left for this turn (set by the hub), or no limit
    wrong_model: str | None = None
    models: list[str] = field(default_factory=list)

    @property
    def client(self) -> ApiSession:
        return self

    def model_ok(self) -> str | None:
        if self.wrong_model:
            return f"the API reported {self.wrong_model}, the profile names {self.profile.model}"
        return None

    async def prompt(
        self, text: str, timeout: float, paused: Callable[[], bool] = lambda: False
    ) -> TurnResult:
        """One turn: the model works until it stops calling tools. Time while `paused()` (the user deciding a
        request) doesn't count against `timeout`."""
        self.provider.user(text)
        specs = await self.tools.specs() if self.tools else []
        texts: list[str] = []
        usage: dict[str, int] = {}
        clock = _Clock(timeout, paused)
        seen = len(self.models)
        for _ in range(MAX_ROUNDS):
            reply = await clock.run(self.provider.call(specs))
            if reply is None:
                return self._result("timeout", texts, usage, clock, seen)
            for k, v in reply.usage.items():
                usage[k] = usage.get(k, 0) + v
            self.models.append(reply.model)
            if not same_model(reply.model, self.profile.model):  # R4.7: nothing it asked for runs
                self.wrong_model = self.wrong_model or reply.model
                self._skip(reply.calls, "not run: the reply came from another model")
                return self._result("wrong_model", texts, usage, clock, seen)
            if reply.text:
                texts.append(reply.text)
            if reply.stop in ("cut", "refusal"):
                self._skip(reply.calls, "not run: the reply was cut off or refused")
                return self._result(
                    "max_tokens" if reply.stop == "cut" else "refusal", texts, usage, clock, seen
                )
            if self.usd_left is not None and self._cost(usage) >= self.usd_left:
                self._skip(reply.calls, "not run: the money budget ran out")
                return self._result("budget", texts, usage, clock, seen)
            if reply.stop == "pause":  # a server tool paused the turn: continue it
                continue
            if not reply.calls:
                return self._result("end_turn", texts, usage, clock, seen)
            results = await clock.run(asyncio.gather(*(self._run(c) for c in reply.calls)), tool=True)
            if results is None:
                self._skip(reply.calls, "not run: the turn's time ran out")
                return self._result("timeout", texts, usage, clock, seen)
            self.provider.results(
                [(cid, out, err) for (cid, _, _), (out, err) in zip(reply.calls, results, strict=True)]
            )
        return self._result("max_turn_requests", texts, usage, clock, seen)

    async def _run(self, call: Call) -> tuple[str, bool]:
        _, name, args = call
        if args is None:
            return "not run: the arguments weren't a JSON object", True
        assert self.tools is not None
        return await self.tools.call(name, args)

    def _skip(self, calls: list[Call], why: str) -> None:
        """Answer calls that won't run, so the conversation stays valid for a follow-up turn."""
        if calls:
            self.provider.results([(cid, why, True) for cid, _, _ in calls])

    def _cost(self, usage: dict[str, int]) -> float:
        p = self.profile
        tokens_in = sum(
            usage.get(k, 0) for k in ("input_tokens", "cached_read_tokens", "cached_write_tokens")
        )
        return (tokens_in * (p.price_in or 0) + usage.get("output_tokens", 0) * (p.price_out or 0)) / 1e6

    def _result(
        self, stop: str, texts: list[str], usage: dict[str, int], clock: _Clock, seen: int
    ) -> TurnResult:
        return TurnResult(
            stop,
            "\n".join(texts),
            usage or None,
            round(clock.active, 1),
            self.models[seen:],
            None,
            self.model_ok() if stop == "wrong_model" else None,
        )


class _Clock:
    """A turn's time: everything counts except time a tool call spends waiting for the user."""

    def __init__(self, timeout: float, paused: Callable[[], bool]) -> None:
        self.timeout = timeout
        self.paused = paused
        self.active = 0.0

    async def run(self, work: Any, tool: bool = False) -> Any:
        """The result of `work`, or None if the turn's time runs out first (the work is cancelled)."""
        task = asyncio.ensure_future(work)
        loop = asyncio.get_running_loop()
        last = loop.time()
        try:
            while True:
                done, _ = await asyncio.wait({task}, timeout=POLL)
                now = loop.time()
                if not (tool and self.paused()):
                    self.active += now - last
                last = now
                if done:
                    return task.result()
                if self.active >= self.timeout:
                    task.cancel()
                    await asyncio.wait({task}, timeout=10)
                    return None
        except asyncio.CancelledError:
            task.cancel()
            raise


@contextlib.asynccontextmanager
async def open_api_session(
    profile: Profile, server: McpEndpoint | None, log: Path
) -> AsyncIterator[ApiSession]:
    """The session for a direct-API profile: its provider client, and the delegation's proxied tools if any
    (a consult has none)."""
    key = os.environ.get(profile.auth_env)
    if not key:
        raise RuntimeError(f"{profile.auth_env} isn't set: the API needs its key")
    note = _noter(log)
    provider: _Provider = (
        _Anthropic(profile, key, note) if profile.api == "anthropic" else _OpenAI(profile, key)
    )
    try:
        if server is None:
            yield ApiSession(profile, provider, None, note)
            return
        # no read timeout: a proxied call may wait for the user; the hub's own hold timeout ends it
        http = httpx2.AsyncClient(
            headers={"Authorization": f"Bearer {server.token}"},
            timeout=httpx2.Timeout(SETUP_TIMEOUT, read=None),
        )
        async with (
            http,
            streamable_http_client(server.url, http_client=http) as (read, write),
            ClientSession(read, write) as mcp,
        ):
            await asyncio.wait_for(mcp.initialize(), SETUP_TIMEOUT)
            yield ApiSession(profile, provider, _Tools(mcp), note)
    finally:
        await provider.close()


class _Tools:
    """The delegation's proxied tools, through its tokened MCP endpoint (the same checks as for a harness)."""

    def __init__(self, mcp: ClientSession) -> None:
        self.mcp = mcp
        self._specs: list[dict[str, Any]] | None = None

    async def specs(self) -> list[dict[str, Any]]:
        if self._specs is None:
            listed = await asyncio.wait_for(self.mcp.list_tools(), SETUP_TIMEOUT)
            self._specs = [
                {"name": t.name, "description": t.description or "", "schema": t.input_schema}
                for t in listed.tools
            ]
        return self._specs

    async def call(self, name: str, args: dict[str, Any]) -> tuple[str, bool]:
        try:
            result = await self.mcp.call_tool(
                name, args
            )  # bounded by the turn's clock and the hub's timeouts
        except Exception as e:  # nothing of the hub's internals goes back to the model
            return f"refused: the call failed ({type(e).__name__})", True
        text = "".join(getattr(c, "text", "") for c in result.content)
        return text, bool(result.is_error)


class _Provider:
    async def call(self, tools: list[dict[str, Any]]) -> Reply:
        raise NotImplementedError

    def user(self, text: str) -> None:
        raise NotImplementedError

    def results(self, results: list[tuple[str, str, bool]]) -> None:
        raise NotImplementedError

    async def close(self) -> None:
        return None


class _Anthropic(_Provider):
    def __init__(self, profile: Profile, key: str, note: Callable[[str], None]) -> None:
        import anthropic  # here, not at the top: the SDK takes a second to import; the hub must start fast

        self.sdk = anthropic
        self.profile = profile
        self.note = note
        # no retries: a usage limit is reported once, never retried (R4.5)
        self.client = anthropic.AsyncAnthropic(api_key=key, base_url=profile.base_url or None, max_retries=0)
        self.messages: list[dict[str, Any]] = []

    def user(self, text: str) -> None:
        self.messages.append({"role": "user", "content": text})

    async def call(self, tools: list[dict[str, Any]]) -> Reply:
        defs: list[dict[str, Any]] = [
            {"name": t["name"], "description": t["description"], "input_schema": t["schema"]} for t in tools
        ]
        defs += [SERVER_TOOLS[name] for name in self.profile.server_tools]
        params: dict[str, Any] = {
            "model": self.profile.model,
            "max_tokens": MAX_TOKENS,
            "messages": self.messages,
        }
        if defs:
            params["tools"] = defs
        try:
            async with self.client.messages.stream(**params) as stream:
                message = await stream.get_final_message()
        except self.sdk.RateLimitError as e:
            raise UsageLimit("the API's rate or usage limit", _retry_after(e.response.headers)) from None
        except self.sdk.APIStatusError as e:
            if e.status_code in (402, 529) or "billing" in str(e).lower():
                raise UsageLimit(f"the API refused: {e.status_code}", "unknown") from None
            raise
        self.messages.append({"role": "assistant", "content": message.content})
        calls: list[Call] = [
            (b.id, b.name, dict(b.input) if isinstance(b.input, dict) else None)
            for b in message.content
            if b.type == "tool_use"
        ]
        for b in message.content:
            if b.type == "server_tool_use":  # ran at Anthropic: noted, since no proxy saw it
                self.note(f"server tool {b.name}: {json.dumps(b.input)[:500]}")
        text = "".join(b.text for b in message.content if b.type == "text")
        stop = {"tool_use": "tools", "pause_turn": "pause", "max_tokens": "cut", "refusal": "refusal"}
        u = message.usage
        server = getattr(u, "server_tool_use", None)
        usage = {
            "input_tokens": u.input_tokens,
            "output_tokens": u.output_tokens,
            "cached_read_tokens": u.cache_read_input_tokens or 0,
            "cached_write_tokens": u.cache_creation_input_tokens or 0,
            "server_tool_uses": sum(
                v or 0 for k, v in (server.model_dump() if server else {}).items() if k.endswith("_requests")
            ),
        }
        return Reply(message.model, text, calls, stop.get(str(message.stop_reason), "end"), usage)

    def results(self, results: list[tuple[str, str, bool]]) -> None:
        blocks = [
            {"type": "tool_result", "tool_use_id": cid, "content": text, "is_error": err}
            for cid, text, err in results
        ]
        self.messages.append({"role": "user", "content": blocks})

    async def close(self) -> None:
        await self.client.close()


class _OpenAI(_Provider):
    def __init__(self, profile: Profile, key: str) -> None:
        assert profile.base_url is not None  # required for api = "openai" (config)
        self.profile = profile
        self.url = profile.base_url.rstrip("/") + "/chat/completions"
        self.http = httpx2.AsyncClient(
            headers={"Authorization": f"Bearer {key}"}, timeout=httpx2.Timeout(600.0)
        )
        self.messages: list[dict[str, Any]] = []

    def user(self, text: str) -> None:
        self.messages.append({"role": "user", "content": text})

    async def call(self, tools: list[dict[str, Any]]) -> Reply:
        body: dict[str, Any] = {"model": self.profile.model, "messages": self.messages}
        if tools:
            body["tools"] = [
                {
                    "type": "function",
                    "function": {
                        "name": t["name"],
                        "description": t["description"],
                        "parameters": t["schema"],
                    },
                }
                for t in tools
            ]
        response = await self.http.post(self.url, json=body)
        if response.status_code == 429 or "insufficient_quota" in response.text[:2000]:
            raise UsageLimit(
                f"the API's usage limit ({response.status_code})", _retry_after(response.headers)
            )
        if response.status_code >= 400:
            raise RuntimeError(f"the API answered {response.status_code}: {response.text[:300]}")
        data = response.json()
        choice = data["choices"][0]
        message = choice["message"]
        self.messages.append({k: v for k, v in message.items() if k in ("role", "content", "tool_calls")})
        calls: list[Call] = []
        for call in message.get("tool_calls") or []:
            try:
                args = json.loads(call["function"].get("arguments") or "{}")
            except ValueError:
                args = None
            calls.append((call["id"], call["function"]["name"], args if isinstance(args, dict) else None))
        stop = {"tool_calls": "tools", "length": "cut", "content_filter": "refusal"}
        u = data.get("usage") or {}
        usage = {"input_tokens": u.get("prompt_tokens", 0), "output_tokens": u.get("completion_tokens", 0)}
        finish = stop.get(choice.get("finish_reason"), "end")
        return Reply(str(data.get("model", "")), message.get("content") or "", calls, finish, usage)

    def results(self, results: list[tuple[str, str, bool]]) -> None:
        for cid, text, err in results:
            self.messages.append(
                {"role": "tool", "tool_call_id": cid, "content": ("error: " if err else "") + text}
            )

    async def close(self) -> None:
        await self.http.aclose()


def _retry_after(headers: Any) -> str:
    """When a limit resets, from the response's headers if it says (seconds from now), else "unknown"."""
    value = str(headers.get("retry-after") or "").strip()
    return f"in {value} seconds" if value.isdigit() else "unknown"


def _noter(path: Path) -> Callable[[str], None]:
    def note(line: str) -> None:
        with contextlib.suppress(OSError):
            path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            with open(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600), "a") as f:
                f.write(f"cutout: {line[:2000]}\n")

    return note
