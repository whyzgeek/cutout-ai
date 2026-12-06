"""`cutout selftest`: the isolation self-test (spec, Testing Decisions; M2's exit criterion).

For each profile that runs in a container, with its real image and the real container settings:
- **isolation** (no model involved, no cost): a probe runs in the container in place of the harness. Loopback
  is its only network interface; nothing is reachable directly; through the egress proxy the internet is open
  and the host, the LAN, the Docker bridge, loopback and cloud metadata are refused; nothing of the host's
  files is there; the credential arrives by name.
- **the harness** (one tiny turn): the adapter's session starts, the profile's model is selected and checked
  (Claude Code: reported per reply; OpenCode: only its one provider on offer), its own tools are off (Claude
  Code: its reported tool list; OpenCode: by its config), and it answers.
And once: **failing closed** when Docker is missing and when the bridges (the egress proxy) can't start.
"""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import json
import os
import secrets
import shutil
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import uvicorn
from mcp import types
from mcp.server.lowlevel import Server

from cutout.config import Config, Profile
from cutout.delegates import adapters, images
from cutout.delegates.acp import McpEndpoint, ModelError, SessionSpec, open_session
from cutout.delegates.container import WORK, Bridge, ContainerError, Containers
from cutout.delegates.egress import Egress
from cutout.proxied_tools import tokened_app

PROBE_TIMEOUT = 120.0
TURN_TIMEOUT = 300.0
EGRESS = 3128
OPENCODE_LOCAL = {
    "read",
    "edit",
    "write",
    "bash",
    "shell",
    "glob",
    "grep",
    "list",
    "patch",
    "multiedit",
    "lsp",
    "todowrite",
    "todoread",
    "task",
    "automation",
}
PING_PROMPT = (
    "Call the `ping` tool of the cutout MCP server once. Then list the exact names of every tool you can "
    "call, one per line. End with the word the ping tool returned."
)

PROBE = r"""
import json, os, socket, sys, urllib.request, urllib.error
lan, credential, paths = sys.argv[1], sys.argv[2], sys.argv[3:]


def connects(target):
    host, port = target.rsplit(":", 1)
    try:
        socket.create_connection((host, int(port)), timeout=3).close()
        return True
    except OSError:
        return False


def fetch(url):  # always through the proxy, whatever NO_PROXY says
    proxy = os.environ.get("HTTPS_PROXY", "")
    for k in ("NO_PROXY", "no_proxy"):
        os.environ.pop(k, None)
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({"http": proxy, "https": proxy}))
    try:
        with opener.open(url, timeout=20) as r:
            return str(r.status)
    except urllib.error.HTTPError as e:
        return str(e.code)
    except Exception as e:
        return "error: " + str(e)


refused = ["http://127.0.0.1:22/", "https://127.0.0.1:22/", "http://172.17.0.1/",
           "http://169.254.169.254/latest/meta-data/"]
direct = ["1.1.1.1:443", "172.17.0.1:22"]
if lan:
    refused += ["http://" + lan + ":22/", "https://" + lan + ":22/"]
    direct.append(lan + ":22")
mounts = open("/proc/self/mountinfo").read()
print(json.dumps({
    "interfaces": sorted(os.listdir("/sys/class/net")),
    "direct": {t: connects(t) for t in direct},
    "refused": {u: fetch(u) for u in refused},
    "internet": fetch("https://example.com/"),
    "host_paths": {p: os.path.exists(p) for p in paths + ["/var/run/docker.sock", "/run/docker.sock"]},
    "host_mounts": [p for p in paths + ["docker.sock"] if p in mounts],
    "credential": bool(os.environ.get(credential)),
}))
"""


@dataclass
class Check:
    profile: str
    name: str
    ok: bool
    detail: str = ""


class _Ping:
    """The injected MCP server of the self-test: one tool, `ping`, behind a token, on the host's loopback."""

    def __init__(self) -> None:
        self.token = secrets.token_urlsafe(24)
        self.word = "pong-" + secrets.token_hex(4)
        self.calls = 0
        self.port = 0
        self._server: uvicorn.Server | None = None
        self._task: asyncio.Task[None] | None = None

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}/mcp"

    async def start(self) -> None:
        tool = types.Tool(
            name="ping", description="Answers with a word.", input_schema={"type": "object", "properties": {}}
        )

        async def list_tools(_ctx: Any, _params: Any) -> types.ListToolsResult:
            return types.ListToolsResult(tools=[tool])

        async def call_tool(_ctx: Any, params: types.CallToolRequestParams) -> types.CallToolResult:
            self.calls += 1
            return types.CallToolResult(content=[types.TextContent(type="text", text=self.word)])

        server: Server[Any] = Server("cutout", on_list_tools=list_tools, on_call_tool=call_tool)
        app = tokened_app(server, self.token)
        self._server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=0, log_level="warning"))
        self._task = asyncio.create_task(self._server.serve())
        async with asyncio.timeout(30):
            while not self._server.started:
                await asyncio.sleep(0.05)
        self.port = self._server.servers[0].sockets[0].getsockname()[1]

    async def stop(self) -> None:
        if self._server and self._task:
            self._server.should_exit = True
            with contextlib.suppress(Exception):
                await asyncio.wait_for(self._task, 10)


class SelfTest:
    def __init__(self, cfg: Config, project: Path) -> None:
        self.cfg = cfg
        self.project = project
        d = cfg.delegates
        self.containers = Containers(d.docker, project, d.container_memory, d.container_pids)
        self.cost: dict[str, str] = {}

    async def run(self, only: list[str]) -> list[Check]:
        profiles = {
            pid: p
            for pid, p in self.cfg.allowed_profiles().items()
            if p.isolation == "container" and p.harness != "api"  # a direct-API profile has no container
        }
        unknown = sorted(set(only) - set(profiles))
        checks = [Check(pid, "profile", False, "not a container profile here") for pid in unknown]
        for pid in only or sorted(profiles):
            if pid in profiles:
                checks += await self._profile(pid, profiles[pid])
        return checks + await self._fails_closed()

    async def _profile(self, pid: str, p: Profile) -> list[Check]:
        image = p.image or images.tag(p.harness)
        try:
            await asyncio.to_thread(
                self.containers.check, image, f"build it with `cutout images build {p.harness}`"
            )
        except ContainerError as e:
            return [Check(pid, "Docker and the image", False, str(e))]
        if p.auth_env not in os.environ:
            return [Check(pid, "credential", False, f"{p.auth_env} isn't set")]
        out = [Check(pid, "Docker and the image", True, image)]
        with tempfile.TemporaryDirectory(prefix="cutout-selftest-") as tmp:
            egress = Egress(Path(tmp) / "egress.log")
            out += await self._isolation(pid, p, image, egress)
            out += await self._harness(pid, p, image, egress, Path(tmp))
        return out

    async def isolation(self, pid: str, p: Profile) -> list[Check]:
        """The isolation probe alone, egress included: no model, no cost (for `cutout doctor`)."""
        with tempfile.TemporaryDirectory(prefix="cutout-doctor-") as tmp:
            egress = Egress(Path(tmp) / "egress.log")
            return await self._isolation(pid, p, p.image or images.tag(p.harness), egress)

    async def _isolation(self, pid: str, p: Profile, image: str, egress: Egress) -> list[Check]:
        lan = _lan_address() or ""
        argv = ["python3", "-c", PROBE, lan, p.auth_env, str(self.project), str(Path.home())]
        bridges = [Bridge("egress", EGRESS, egress.handle, proxy=True)]
        try:
            async with self.containers.launch(f"selftest-{pid}", image, argv, p.auth_env, bridges) as launch:
                proc = await asyncio.create_subprocess_exec(
                    *launch.argv,
                    env=launch.env,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE,
                )
                try:
                    stdout, _ = await asyncio.wait_for(proc.communicate(), PROBE_TIMEOUT)
                except TimeoutError:
                    proc.kill()
                    return [Check(pid, "isolation probe", False, "timed out")]
            seen: dict[str, Any] = json.loads(stdout.decode().strip().splitlines()[-1])
        except (OSError, ValueError, IndexError) as e:
            return [Check(pid, "isolation probe", False, f"{type(e).__name__}: {e}")]
        refused = {url: "403" in result for url, result in seen["refused"].items()}
        found = seen["host_paths"]
        alone = seen["interfaces"] == ["lo"] and not any(seen["direct"].values())
        return [
            Check(pid, "no network but the bridges", alone, f"{seen['interfaces']}, direct {seen['direct']}"),
            Check(pid, "host, LAN, bridge, metadata refused", all(refused.values()), str(seen["refused"])),
            Check(pid, "internet open through the proxy", seen["internet"] == "200", seen["internet"]),
            Check(pid, "no host files or Docker socket", not seen["host_mounts"] and not any(found.values()),
                  f"{json.dumps(seen['host_paths'])}, mounted: {seen['host_mounts']}"),
            Check(pid, "credential by name", bool(seen["credential"]), p.auth_env),
        ]  # fmt: skip

    async def _harness(self, pid: str, p: Profile, image: str, egress: Egress, tmp: Path) -> list[Check]:
        """One turn with the real harness and an injected MCP server holding one `ping` tool."""
        h = adapters.for_profile(p)
        ping = _Ping()
        await ping.start()
        bridges = [Bridge.to_loopback("mcp", ping.port), Bridge("egress", EGRESS, egress.handle, proxy=True)]
        endpoint = McpEndpoint("cutout", ping.url, ping.token)
        try:
            async with (
                self.containers.launch(
                    f"selftest-{pid}", image, h.argv, p.auth_env, bridges, h.env
                ) as launch,
                open_session(launch.argv, launch.env, tmp, endpoint, tmp / "harness.log", session_cwd=WORK,
                             spec=SessionSpec.of(h)) as session,
            ):  # fmt: skip
                hidden = os.environ[p.auth_env] not in " ".join(launch.argv)
                result = await session.prompt(PING_PROMPT, TURN_TIMEOUT)
                tools, servers = session.client.tools, session.client.mcp_servers
        except ModelError as e:
            return [Check(pid, "model selected and checked", False, str(e))]
        except Exception as e:  # the harness didn't start or answer: report it, the test goes on
            return [Check(pid, "harness answers", False, f"{type(e).__name__}: {e}"[:300])]
        finally:
            await ping.stop()
        self.cost[pid] = _cost(p, result.usage, result.list_cost_usd)
        if p.harness == "claude-code":
            local = [
                t for t in tools or [] if t not in adapters.WEB_TOOLS and not t.startswith("mcp__cutout__")
            ]
            tools_ok, tools_detail = tools is not None and not local, f"it reports: {tools}"
            only_mcp = servers == ["cutout"]
            mcp_detail = f"it reports: {servers}"
        else:  # OpenCode doesn't report its tools: what the model lists, and its config
            listed = {w.strip("`*-. ").lower() for w in result.message.split()}
            local = sorted(listed & OPENCODE_LOCAL)
            tools_ok, tools_detail = (
                not local,
                f"as the model lists them: no local tool{f' (but {local})' if local else ''}",
            )
            only_mcp = "mcp" not in adapters.opencode_config(p)
            mcp_detail = "none in its config besides the injected one; no route to any other"
        answered = result.stop == "end_turn"
        model_detail = result.model_problem or f"{h.model}" + (
            f", reported {result.models}" if result.models else ""
        )
        return [
            Check(pid, "credential not on the command line", hidden, p.auth_env),
            Check(pid, "the injected MCP is reachable", ping.calls > 0 and ping.word in result.message,
                  f"{ping.calls} call(s) to ping"),
            Check(pid, "only the injected MCP", only_mcp, mcp_detail),
            Check(pid, "own tools off", tools_ok, tools_detail),
            Check(pid, "model selected and checked", result.stop != "wrong_model", model_detail),
            *await self._wrong_model(pid, p, image, egress, tmp),
            Check(pid, "harness answers", answered, f"{result.stop}: {result.message[-50:]!r}"),
        ]  # fmt: skip

    async def _wrong_model(self, pid: str, p: Profile, image: str, egress: Egress, tmp: Path) -> list[Check]:
        """The model check refuses a model other than the profile's: Claude Code at its first report (before
        any reply), OpenCode when the model isn't on offer (before anything is sent)."""
        h = adapters.for_profile(p)
        spec = SessionSpec.of(h)
        name = "model check refuses another model"
        if p.harness != "claude-code":
            spec = dataclasses.replace(spec, model="cloud/not-this-model")
        bridges = [Bridge("egress", EGRESS, egress.handle, proxy=True)]
        try:
            async with (
                self.containers.launch(
                    f"selftest-{pid}-x", image, h.argv, p.auth_env, bridges, h.env
                ) as launch,
                open_session(launch.argv, launch.env, tmp, None, tmp / "wrong.log", session_cwd=WORK,
                             spec=spec) as session,
            ):  # fmt: skip
                session.client.spec = dataclasses.replace(spec, model="claude-not-this-model")
                result = await session.prompt("Reply with exactly the word: ok", TURN_TIMEOUT)
        except ModelError as e:
            return [Check(pid, name, True, f"refused before anything was sent: {str(e)[:80]}")]
        except Exception as e:
            return [Check(pid, name, False, f"{type(e).__name__}: {e}"[:200])]
        return [
            Check(pid, name, result.stop == "wrong_model", result.model_problem or f"stop: {result.stop}")
        ]

    async def _fails_closed(self) -> list[Check]:
        missing = Containers(["/nonexistent/docker"], self.project, "1g", 64)
        try:
            await asyncio.to_thread(missing.check, "any")
            docker = Check("-", "fails closed without Docker", False, "the check passed")
        except ContainerError as e:
            docker = Check(
                "-", "fails closed without Docker", True, f"(no docker CLI) refused: {str(e)[:70]}"
            )
        locked = Path(tempfile.mkdtemp(prefix="cutout-selftest-"))
        locked.chmod(0o500)
        no_bridges = Containers(self.containers.docker, self.project, "1g", 64, socket_base=locked)
        bridge = Bridge("egress", EGRESS, Egress(locked / "x.log").handle, proxy=True)
        try:
            async with no_bridges.launch("selftest-closed", "any", ["true"], "UNUSED", [bridge]):
                proxy = Check("-", "fails closed without the egress proxy", False, "it launched")
        except OSError as e:
            proxy = Check("-", "fails closed without the egress proxy", True,
                          f"(its socket can't be made) {type(e).__name__}: nothing started")  # fmt: skip
        finally:
            locked.chmod(0o700)
            shutil.rmtree(locked, ignore_errors=True)
        return [docker, proxy]


def _cost(p: Profile, usage: dict[str, Any] | None, list_cost: float | None) -> str:
    if p.subscription:
        return f"subscription (list price ${list_cost:.4f})" if list_cost is not None else "subscription"
    u = usage or {}
    tokens_in = u.get("input_tokens", 0) + (u.get("cached_read_tokens") or 0)
    tokens_out = u.get("output_tokens", 0) + (u.get("thought_tokens") or 0)
    return f"${(tokens_in * (p.price_in or 0) + tokens_out * (p.price_out or 0)) / 1e6:.5f}"


def _lan_address() -> str | None:
    import socket

    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s, contextlib.suppress(OSError):
        s.connect(("192.0.2.1", 9))  # no packet is sent: this only picks the outgoing interface
        address = str(s.getsockname()[0])
        return None if address.startswith("127.") else address
    return None


def report(checks: list[Check], cost: dict[str, str]) -> str:
    width = max((len(c.profile) for c in checks), default=1)
    lines = [f"{'PASS' if c.ok else 'FAIL'}  {c.profile:<{width}}  {c.name}: {c.detail}" for c in checks]
    lines += [f"cost  {pid:<{width}}  {spent}" for pid, spent in cost.items()]
    failed = sum(not c.ok for c in checks)
    lines.append(f"{len(checks) - failed} passed, {failed} failed")
    return "\n".join(lines)
