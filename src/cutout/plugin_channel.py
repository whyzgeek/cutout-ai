"""The channel from the thin driver plugin to the hub (D17, D18).

The plugin runs inside the driver harness (OpenCode) and enforces nothing. The hub listens on a Unix socket
in the user's runtime folder (`$XDG_RUNTIME_DIR`, else `/tmp`: socket paths are limited to about 108 bytes,
so not in the project), `cutout-<project id>-<pid>.sock`: <project id> is a hash of the project's real path,
and <pid> the hub's parent, the OpenCode process that started it. It accepts a report only from that very
process (the kernel's peer credentials), which is where the plugin runs. Commands the driver model runs are
other processes, so they can't post a report, even though they could find the socket. The plugin reports:
- `hello`: it's loaded, with the driver's tools (names and schemas);
- `approval`: the user's answer (`once`, `always`, `reject`) to an OpenCode prompt for `cutout_approve`, with
  that call's own arguments. An approval counts only on a fresh `once` for the exact call, used once (D18);
- `tool_run`: a tool's real execution and output. The hub keeps only runs it is waiting for: a delegate's
  plugin-tool call it has just asked the driver to run (D17); anything else is dropped.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import os
import socket
import struct
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

MAX_BODY = 1_000_000
READ_TIMEOUT = 5.0
ANSWER_WAIT = 15.0  # seconds `approve` waits for the plugin's report of the user's answer
ANSWER_FRESH = 30.0  # an answer older than this doesn't count (no replaying old answers)
HELLO_WAIT = 20.0  # seconds a delegation that names plugin tools waits for the plugin to list them


@dataclass
class _Expected:
    tool: str
    arguments: dict[str, Any]
    output: asyncio.Future[str] = field(repr=False)


@dataclass
class Channel:
    project: Path
    parent: int = field(default_factory=os.getppid)  # the driver harness process, where the plugin runs
    loaded: bool = False
    tools: list[dict[str, Any]] = field(default_factory=list)  # the driver's tools, from the plugin's hello
    approvals: list[dict[str, Any]] = field(default_factory=list)  # fresh answers not yet used
    _expected: list[_Expected] = field(default_factory=list)
    _changed: asyncio.Condition = field(default_factory=asyncio.Condition)
    _server: asyncio.Server | None = None

    @property
    def path(self) -> Path:
        return socket_path(self.project, self.parent)

    # ------------------------------------------------------------ what the hub asks
    async def answer(self, arguments: dict[str, Any], timeout: float = ANSWER_WAIT) -> str | None:
        """The user's newest fresh answer to the OpenCode prompt for this exact `cutout_approve` call,
        used up; or None."""

        def find() -> dict[str, Any] | None:
            self._expire()
            return next((a for a in reversed(self.approvals) if a["input"] == arguments), None)

        with contextlib.suppress(TimeoutError):
            async with asyncio.timeout(timeout), self._changed:
                await self._changed.wait_for(lambda: find() is not None)
        found = find()
        if found is None:
            return None
        self.approvals.remove(found)
        return str(found["reply"])

    def discard(self, arguments: dict[str, Any]) -> None:
        """Use up the answers for this call without counting them (a refused concurrent approve)."""
        self.approvals = [a for a in self.approvals if a["input"] != arguments]

    async def tools_reported(self, names: list[str], timeout: float = HELLO_WAIT) -> bool:
        """Wait until the plugin's hello lists these tools (it says hello every few seconds, and OpenCode may
        register a plugin's tools after the first); False if they aren't there after `timeout`."""
        try:
            async with asyncio.timeout(timeout), self._changed:
                await self._changed.wait_for(lambda: set(names) <= {t["name"] for t in self.tools})
        except TimeoutError:
            return False
        return True

    async def run_output(self, tool: str, arguments: dict[str, Any], timeout: float) -> str | None:
        """The output of the driver running this tool with these arguments from now on, or None in time.
        A run reported before this call, or for other arguments, doesn't count."""
        expected = _Expected(tool, arguments, asyncio.get_running_loop().create_future())
        self._expected.append(expected)
        try:
            return await asyncio.wait_for(asyncio.shield(expected.output), timeout)
        except TimeoutError:
            return None
        finally:
            self._expected.remove(expected)

    def _expire(self) -> None:
        now = time.monotonic()
        self.approvals = [a for a in self.approvals if now - a["at"] <= ANSWER_FRESH]

    # ------------------------------------------------------------ what the plugin says
    async def _report(self, body: dict[str, Any]) -> None:
        kind = body.get("kind")
        async with self._changed:
            self.loaded = True
            if kind == "hello" and isinstance(body.get("tools"), list):
                self.tools = [
                    t for t in body["tools"] if isinstance(t, dict) and isinstance(t.get("name"), str)
                ]
            elif kind == "approval" and isinstance(body.get("input"), dict):
                self._expire()
                self.approvals.append(
                    {"input": body["input"], "reply": body.get("reply"), "at": time.monotonic()}
                )
            elif kind == "tool_run" and isinstance(body.get("input"), dict):
                for expected in self._expected:  # only a run the hub is waiting for; the rest is dropped
                    same = expected.tool == body.get("tool") and expected.arguments == body["input"]
                    if same and not expected.output.done():
                        expected.output.set_result(str(body.get("output", "")))
                        break
            self._changed.notify_all()

    async def _handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        status = 204
        try:
            sock = writer.get_extra_info("socket")
            pid, _, _ = struct.unpack("3i", sock.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))
            if pid != self.parent:  # only the driver harness process itself: where the plugin runs
                status = 403
            else:
                async with asyncio.timeout(READ_TIMEOUT):
                    head = await reader.readuntil(b"\r\n\r\n")
                    length = 0
                    for line in head.decode("latin-1").split("\r\n")[1:]:
                        name, _, value = line.partition(":")
                        if name.strip().lower() == "content-length":
                            length = int(value.strip())
                    if length > MAX_BODY:
                        status = 413
                    else:
                        data = json.loads(await reader.readexactly(length)) if length else None
                        if isinstance(data, dict):
                            await self._report(data)
                        else:
                            status = 400
        except (TimeoutError, ValueError, OSError, asyncio.IncompleteReadError, asyncio.LimitOverrunError):
            status = 400
        with contextlib.suppress(OSError):
            writer.write(f"HTTP/1.1 {status} X\r\nContent-Length: 0\r\nConnection: close\r\n\r\n".encode())
            await writer.drain()
            writer.close()

    async def start(self) -> None:
        for old, pid in _sockets(self.project):  # left by hubs that are gone
            if not _alive(pid):
                with contextlib.suppress(OSError):
                    old.unlink()
        self.path.unlink(missing_ok=True)
        self._server = await asyncio.start_unix_server(self._handle, path=str(self.path))
        self.path.chmod(0o600)

    async def stop(self) -> None:
        if self._server is not None:
            self._server.close()
            with contextlib.suppress(Exception):
                await asyncio.wait_for(self._server.wait_closed(), 5)
        self.path.unlink(missing_ok=True)


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def socket_path(project: Path, pid: int) -> Path:
    """Where the hub of this project, started by process `pid`, listens. The plugin computes the same."""
    return _runtime() / f"cutout-{project_id(project)}-{pid}.sock"


def project_id(project: Path) -> str:
    return hashlib.sha256(str(project.resolve()).encode()).hexdigest()[:16]


def hub_running(project: Path) -> bool:
    """Whether a hub serves this project now (its socket is there and its driver harness is alive)."""
    return any(_alive(pid) for _, pid in _sockets(project))


def _sockets(project: Path) -> list[tuple[Path, int]]:
    found = []
    for sock in _runtime().glob(f"cutout-{project_id(project)}-*.sock"):
        with contextlib.suppress(ValueError):
            found.append((sock, int(sock.stem.rsplit("-", 1)[1])))
    return found


def _runtime() -> Path:
    base = os.environ.get("XDG_RUNTIME_DIR") or "/tmp"
    return Path(base) if os.path.isdir(base) else Path("/tmp")
