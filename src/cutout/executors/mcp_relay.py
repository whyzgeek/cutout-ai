"""The driver harness's own local MCP servers, relayed to delegates (R5.1; architecture §3.4 step 6).

The hub starts each server itself, with the command and environment from the driver's OpenCode config, and
offers its tools to delegates under OpenCode's own names (`<server>_<tool>`) and schemas. A server is started
when a delegation's scope first names its tools; one that doesn't start is reported to the driver, never
skipped silently.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from mcp import types
from mcp.client.session import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client

from cutout.config import DriverSection
from cutout.driver_check import CONFIG_NAMES, read_jsonc

START_TIMEOUT = 30.0
CALL_TIMEOUT = 120.0
STOP_TIMEOUT = 15.0
ENV_REF = re.compile(r"\{env:([A-Za-z_][A-Za-z0-9_]*)\}")


class RelayError(RuntimeError):
    pass


@dataclass
class Server:
    name: str
    command: list[str]
    environment: dict[str, str]
    tools: list[types.Tool] = field(default_factory=list)
    session: ClientSession | None = None
    error: str | None = None
    _stop: asyncio.Event = field(default_factory=asyncio.Event)
    _task: asyncio.Task[None] | None = None


class Relays:
    def __init__(self, driver: DriverSection, logs: Path) -> None:
        self.servers = {s.name: s for s in _configured(driver)}
        self.logs = logs  # each server's stderr goes to <logs>/mcp-<name>.log
        self._lock = asyncio.Lock()

    def names(self, patterns: list[str]) -> list[str]:
        """The servers a scope's tool patterns name (`<server>_<tool>` or `<server>_*`)."""
        return sorted({s for s in self.servers for p in patterns if p.startswith(f"{s}_")})

    async def start(self, names: list[str]) -> None:
        """Make sure these servers run; raise RelayError naming any that don't start."""
        async with self._lock:
            for name in names:
                server = self.servers[name]
                if server.session is None and server.error is None:
                    await self._start(server)
                if server.error is not None:
                    raise RelayError(f"MCP server {name!r} didn't start: {server.error}")

    def tools(self, names: list[str]) -> list[types.Tool]:
        """The relayed tools of these servers, under OpenCode's names, with their own schemas."""
        found = []
        for name in names:
            for tool in self.servers[name].tools:
                found.append(tool.model_copy(update={"name": f"{name}_{tool.name}"}))
        return found

    def owner(self, relayed: str, names: list[str]) -> tuple[Server, str] | None:
        """Which server and tool a relayed name stands for, among the servers this delegation has."""
        for name in names:
            server = self.servers[name]
            prefix = f"{name}_"
            if relayed.startswith(prefix) and any(t.name == relayed[len(prefix) :] for t in server.tools):
                return server, relayed[len(prefix) :]
        return None

    async def call(self, server: Server, tool: str, args: dict[str, Any]) -> types.CallToolResult:
        if server.session is None:
            raise RelayError(f"MCP server {server.name!r} isn't running")
        async with asyncio.timeout(CALL_TIMEOUT):
            return await server.session.call_tool(tool, args)

    async def close(self) -> None:
        for server in self.servers.values():
            server._stop.set()
            if server._task is not None:
                with contextlib.suppress(Exception):
                    await asyncio.wait_for(server._task, STOP_TIMEOUT)

    async def _start(self, server: Server) -> None:
        """Run the client in its own task (the stdio client's cancel scopes must close in the task that
        opened them), and wait until it has listed its tools."""
        ready = asyncio.get_running_loop().create_future()

        async def run() -> None:
            env = {
                **os.environ,
                **{
                    k: ENV_REF.sub(lambda m: os.environ.get(m.group(1), ""), v)
                    for k, v in server.environment.items()
                },
            }
            params = StdioServerParameters(command=server.command[0], args=server.command[1:], env=env)
            self.logs.mkdir(parents=True, exist_ok=True)
            try:
                with (self.logs / f"mcp-{server.name}.log").open("a") as errlog:
                    async with (
                        stdio_client(params, errlog=errlog) as (read, write),
                        ClientSession(read, write) as session,
                    ):
                        async with asyncio.timeout(START_TIMEOUT):
                            await session.initialize()
                            listed = await session.list_tools()
                        server.tools, server.session = list(listed.tools), session
                        ready.set_result(None)
                        await server._stop.wait()
            except BaseException as e:  # noqa: BLE001: whatever it was, the server isn't usable
                server.error = f"{type(e).__name__}: {e}"[:300]
                if not ready.done():
                    ready.set_result(None)
            finally:
                server.session = None
                if not server._stop.is_set() and server.error is None:
                    server.error = "it stopped"  # it ended on its own: report it, don't restart it quietly

        server._task = asyncio.create_task(run())
        try:
            await asyncio.wait_for(asyncio.shield(ready), START_TIMEOUT + 5)
        except TimeoutError:
            server.error = "it didn't answer in time"
            server._stop.set()


def _configured(driver: DriverSection) -> list[Server]:
    """The driver's enabled local MCP servers, except the hub itself."""
    servers: list[Server] = []
    for name in CONFIG_NAMES:
        path = driver.config_dir / name
        if not path.is_file():
            continue
        mcp = read_jsonc(path).get("mcp")
        table = mcp.get("servers", {}) if isinstance(mcp, dict) else {}
        for server_name, spec in table.items() if isinstance(table, dict) else []:
            if (
                not isinstance(spec, dict)
                or spec.get("type", "local") != "local"
                or spec.get("enabled") is False
                or spec.get("disabled") is True  # OpenCode's own switch
            ):
                continue
            command = spec.get("command")
            if not isinstance(command, list) or not command or _is_hub(command):
                continue
            env = spec.get("environment") or {}
            servers.append(
                Server(server_name, [str(c) for c in command], {str(k): str(v) for k, v in env.items()})
            )
    return servers


def _is_hub(command: list[str]) -> bool:
    words = [Path(str(c)).name for c in command]
    return "hub" in words and any(w == "cutout" or w.startswith("cutout") for w in words)
