"""The scripted fake delegate: an ACP agent with no model, for deterministic tests.

usage: fake_delegate.py <scenario.json> <trace.jsonl>
       fake_delegate.py '<scenario JSON>' -       (in a container: the scenario inline, the trace on stderr,
                                                   one "TRACE <json>" line each, kept by the hub in its log)

The scenario is a list of turns, or {"turns": [...], "models": [...]} to also offer an ACP `model` option
with those values (as Claude Code does). Turn n is played for the n-th prompt. Each turn is a list of actions:
  {"say": "text"}                                 send an agent message chunk ("{{prompt:REGEX}}" in it
                                                  becomes the first match of REGEX in this turn's prompt)
  {"call": "tool", "args": {...}}                 call a tool of the injected "cutout" MCP server
  {"call": "tool", "args": {...}, "token": "x"}   the same with another token ("" sends none)
      a string argument "{{match:REGEX}}" becomes the first match of REGEX in an earlier reply
  {"parallel": [actions]}                         run several calls at once (each in its own thread)
  {"sleep": seconds}                              stay busy (cancellable)
  {"tokens": {"inputTokens": n, ...}}             usage returned with the turn
  {"fail": "message", "data": {...}}              the turn fails with this error (e.g. a usage limit; data:
                                                  as Claude Code's adapter sends it, optional)
  {"sdk": {...}}                                  a raw SDK message, as Claude Code's adapter sends them
  {"permission": {"title": ..., "kind": ...}}     ask the client's permission for a tool call
  {"probe": {"paths": [...], "write": [...], "connect": ["host:port"], "resolve": ["name"], "fetch": [url]}}
                                                  look around (in a container): which paths exist, which
                                                  folders can be written, what can be reached (fetch:
                                                  through $HTTPS_PROXY, whatever NO_PROXY says); traced as
                                                  {"probe": {"paths": {p: bool}, "write": ..., ...}}

The trace gets one JSON line for everything the delegate received, so tests can check what crossed:
  {"servers": [...], "cwd": ..., "env": {...}}    at session start
  {"prompt": "text"}                              each prompt
  {"call": tool, "args": ..., "status": http, "reply": text, "is_error": bool}   each tool call
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import re
import socket
import sys
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path
from typing import Any, Literal

from acp import PROTOCOL_VERSION, run_agent
from acp import schema as s
from acp.exceptions import RequestError

CALL_TIMEOUT = 120  # a call can be held while the user decides


class FakeDelegate:
    def __init__(self, scenario: str, trace: str) -> None:
        text = scenario if scenario.lstrip()[:1] in ("[", "{") else Path(scenario).read_text()
        loaded = json.loads(text)
        self.models: list[str] = loaded.get("models", []) if isinstance(loaded, dict) else []
        self.turns: list[list[dict[str, Any]]] = loaded["turns"] if isinstance(loaded, dict) else loaded
        self.trace_path = None if trace == "-" else Path(trace)
        self.prompts = 0
        self.conn: Any = None
        self.servers: dict[str, tuple[str, str]] = {}  # name -> (url, Authorization header)
        self.cancelled = asyncio.Event()
        self.replies: list[str] = []
        self.prompt_text = ""

    def on_connect(self, conn: Any) -> None:
        self.conn = conn

    def trace(self, record: dict[str, Any]) -> None:
        if self.trace_path is None:
            print("TRACE " + json.dumps(record), file=sys.stderr, flush=True)
            return
        with self.trace_path.open("a") as f:
            f.write(json.dumps(record) + "\n")

    async def initialize(self, protocol_version: int, **kw: Any) -> s.InitializeResponse:
        return s.InitializeResponse(
            protocol_version=PROTOCOL_VERSION, agent_capabilities=s.AgentCapabilities()
        )

    async def new_session(
        self, cwd: str, mcp_servers: list[Any] | None = None, **kw: Any
    ) -> s.NewSessionResponse:
        for m in mcp_servers or []:
            auth = next((h.value for h in m.headers if h.name == "Authorization"), "")
            self.servers[m.name] = (m.url, auth)
        self.trace({"servers": sorted(self.servers), "cwd": cwd, "env": dict(os.environ), "meta": kw})
        return s.NewSessionResponse(session_id=f"fake-{uuid.uuid4().hex[:8]}", config_options=self._options())

    def _options(self, current: str = "default") -> list[Any] | None:
        if not self.models:
            return None
        values = [s.SessionConfigSelectOption(value=v, name=v) for v in self.models]
        return [
            s.SessionConfigOptionSelect(
                id="model", name="Model", type="select", current_value=current, options=values
            )
        ]

    async def set_config_option(self, config_id: str, session_id: str, value: Any, **kw: Any) -> Any:
        self.trace({"set": {config_id: value}})
        return s.SetSessionConfigOptionResponse(config_options=self._options(str(value)) or [])

    async def cancel(self, session_id: str, **kw: Any) -> None:
        self.cancelled.set()

    async def prompt(self, session_id: str, prompt: list[Any], **kw: Any) -> s.PromptResponse:
        n, self.prompts = self.prompts, self.prompts + 1
        self.prompt_text = "\n".join(getattr(b, "text", "") for b in prompt)
        self.trace({"prompt": self.prompt_text, "t": time.time()})
        self.cancelled.clear()
        self.usage: s.Usage | None = None
        for action in self.turns[n] if n < len(self.turns) else []:
            if self.cancelled.is_set():
                break
            if "fail" in action:
                raise RequestError(-32000, action["fail"], action.get("data"))
            if "tokens" in action:
                self.usage = s.Usage.model_validate(action["tokens"])
                continue
            await self.do(session_id, action)
        stop: Literal["cancelled", "end_turn"] = "cancelled" if self.cancelled.is_set() else "end_turn"
        return s.PromptResponse(stop_reason=stop, usage=self.usage)

    async def do(self, sid: str, a: dict[str, Any]) -> None:
        if "say" in a:
            text = re.sub(r"\{\{prompt:(.+?)\}\}", lambda m: _first(m.group(1), self.prompt_text), a["say"])
            text = self.fill(text)  # and {{match:REGEX}} from an earlier reply
            chunk = s.AgentMessageChunk(
                session_update="agent_message_chunk", content=s.TextContentBlock(type="text", text=text)
            )
            await self.conn.session_update(sid, chunk)
        elif "list" in a:  # the tools the hub offers, as the delegate sees them
            await asyncio.to_thread(self.list_tools)
        elif "call" in a:
            args = {k: self.fill(v) for k, v in a.get("args", {}).items()}
            await asyncio.to_thread(self.call, a["call"], args, a.get("token"))
        elif "parallel" in a:
            await asyncio.gather(*(self.do(sid, b) for b in a["parallel"]))
        elif "sdk" in a:
            await self.conn.ext_notification("_claude/sdkMessage", {"message": a["sdk"]})
        elif "permission" in a:
            options = [
                s.PermissionOption(option_id=kind, name=kind, kind=kind)
                for kind in ("allow_once", "allow_always", "reject_once")
            ]
            call = s.ToolCallUpdate(tool_call_id=uuid.uuid4().hex[:8], **a["permission"])
            answer = await self.conn.request_permission(session_id=sid, tool_call=call, options=options)
            outcome = answer.outcome
            self.trace(
                {"permission": a["permission"], "answer": getattr(outcome, "option_id", outcome.outcome)}
            )
        elif "probe" in a:
            self.trace({"probe": await asyncio.to_thread(_probe, a["probe"])})
        elif "sleep" in a:
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self.cancelled.wait(), a["sleep"])

    def fill(self, value: Any) -> Any:
        """Each "{{match:REGEX}}" in a string becomes the first match of REGEX in an earlier reply."""
        if not isinstance(value, str) or "{{match:" not in value:
            return value

        def first(m: re.Match[str]) -> str:
            for reply in self.replies:
                found = re.search(m.group(1), reply)
                if found:
                    return found.group(0)
            return m.group(0)

        return re.sub(r"\{\{match:(.+?)\}\}", first, value)

    def list_tools(self) -> None:
        tools = json.loads(self.post("tools/list", {}, None)[1])["result"]["tools"]
        self.trace({"tools": {t["name"]: t.get("description", "") for t in tools}})

    def call(self, tool: str, args: dict[str, Any], token: str | None) -> None:
        record: dict[str, Any] = {"call": tool, "args": args}
        try:
            status, body = self.post("tools/call", {"name": tool, "arguments": args}, token)
            result = json.loads(body).get("result", {})
            record["status"] = status
            record["reply"] = "".join(c.get("text", "") for c in result.get("content", []))
            record["is_error"] = bool(result.get("isError"))
        except urllib.error.HTTPError as e:
            record.update(status=e.code, reply=e.read().decode(errors="replace"), is_error=True)
        self.replies.append(record.get("reply", ""))
        self.trace(record)

    def post(self, method: str, params: dict[str, Any], token: str | None) -> tuple[int, bytes]:
        """One JSON-RPC request to the hub's cutout tools; `token` replaces the credentials ("": none)."""
        url, auth = self.servers["cutout"]
        if token is not None:
            auth = f"Bearer {token}" if token else ""
        body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": params}).encode()
        headers = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream"}
        if auth:
            headers["Authorization"] = auth
        req = urllib.request.Request(url, data=body, method="POST", headers=headers)
        with urllib.request.urlopen(req, timeout=CALL_TIMEOUT) as r:
            return r.status, r.read()


def _probe(spec: dict[str, list[str]]) -> dict[str, Any]:
    def writable(folder: str) -> bool:
        try:
            probe = Path(folder) / f".probe-{uuid.uuid4().hex[:6]}"
            probe.write_text("x")
            probe.unlink()
            return True
        except OSError:
            return False

    def connects(target: str) -> bool:
        host, _, port = target.rpartition(":")
        try:
            socket.create_connection((host, int(port)), timeout=3).close()
            return True
        except OSError:
            return False

    def resolves(name: str) -> bool:
        try:
            socket.getaddrinfo(name, 443)
            return True
        except OSError:
            return False

    def fetch(url: str) -> str:
        proxy = os.environ.get("HTTPS_PROXY", "")
        for name in ("NO_PROXY", "no_proxy"):  # urllib would go direct for these: ask the proxy itself
            os.environ.pop(name, None)
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({"http": proxy, "https": proxy}))
        try:
            with opener.open(url, timeout=15) as r:
                return str(r.status)
        except urllib.error.HTTPError as e:
            return str(e.code)
        except Exception as e:  # e.g. "Tunnel connection failed: 403 Forbidden"
            return f"error: {e}"

    return {
        "fetch": {u: fetch(u) for u in spec.get("fetch", [])},
        "interfaces": sorted(os.listdir("/sys/class/net")) if os.path.isdir("/sys/class/net") else [],
        "paths": {p: os.path.exists(p) for p in spec.get("paths", [])},
        "write": {p: writable(p) for p in spec.get("write", [])},
        "connect": {t: connects(t) for t in spec.get("connect", [])},
        "resolve": {n: resolves(n) for n in spec.get("resolve", [])},
    }


def _first(pattern: str, text: str) -> str:
    found = re.search(pattern, text)
    return found.group(0) if found else ""


if __name__ == "__main__":
    asyncio.run(run_agent(FakeDelegate(sys.argv[1], sys.argv[2])))  # type: ignore[arg-type]
    sys.exit(0)
