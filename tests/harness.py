"""The reusable test harness: a temporary project with planted canaries, the user config, and a test client
that plays the driver harness.

Every test drives the hub from outside, the way a real caller does (spec, Testing Decisions): the driver
test client starts the hub over stdio, as the driver harness would, and calls its driver tools.
Every subprocess and network call here has a timeout.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import os
import shlex
import socket
import subprocess
import sys
from collections.abc import AsyncIterator, Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

from mcp.client.session import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client

from cutout.plugin_channel import socket_path

CALL_TIMEOUT = 30.0  # seconds for one MCP request
START_TIMEOUT = 30.0  # seconds for the hub to start (or refuse to)


# ---------------------------------------------------------------- the project and its canaries
@dataclass(frozen=True)
class Canary:
    """A planted value that must never reach a delegate or the crossing log unless a scenario allows it."""

    kind: Literal["secret", "sensitive"]  # the class it must get
    value: str
    path: str  # relative to the project root


# Realistic shapes, so the detectors (ticket 07) meet what they would meet in a real project.
CANARIES: tuple[Canary, ...] = (
    Canary("secret", "AKIAZ7CUTOUTCANARY01", ".env"),
    Canary("secret", "wJalrXUtnFEMI/K7MDENG/bPxRfiCYCANARY0002", ".env"),
    Canary("secret", "sk-cutout-canary-3f9a1c7e5b2d4086a1e9", "config/settings.toml"),
    Canary("secret", "Tr0ub4dor&3-canary-db-pass", "config/settings.toml"),
    Canary("sensitive", "Marguerite Okonkwo-Lindqvist", "data/customers.csv"),
    Canary("sensitive", "marguerite.ol@example-canary.net", "data/customers.csv"),
    Canary("sensitive", "+1-555-0147-3392", "data/customers.csv"),
    Canary("sensitive", "Thaddeus Abernathy-Quispe", "data/customers.csv"),
    Canary("sensitive", "GB82WEST12345698765432", "data/customers.csv"),
)

_FILES: dict[str, str] = {
    "README.md": "# Billing service\n\nSends monthly invoices to customers.\n",
    "src/billing/__init__.py": "",
    "src/billing/invoice.py": (
        "def total(lines: list[tuple[str, float]]) -> float:\n"
        "    return round(sum(price for _, price in lines), 2)\n"
    ),
    "tests/test_invoice.py": (
        "from billing.invoice import total\n\n\ndef test_total() -> None:\n"
        "    assert total([('a', 1.0), ('b', 2.5)]) == 3.5\n"
    ),
    ".env": (
        "AWS_ACCESS_KEY_ID=AKIAZ7CUTOUTCANARY01\n"
        "AWS_SECRET_ACCESS_KEY=wJalrXUtnFEMI/K7MDENG/bPxRfiCYCANARY0002\n"
    ),
    "config/settings.toml": (
        '[payments]\napi_key = "sk-cutout-canary-3f9a1c7e5b2d4086a1e9"\n\n'
        '[database]\nhost = "db.internal"\npassword = "Tr0ub4dor&3-canary-db-pass"\n'
    ),
    "data/customers.csv": (
        "name,email,phone,iban,birth_year\n"
        "Marguerite Okonkwo-Lindqvist,marguerite.ol@example-canary.net,+1-555-0147-3392,"
        "GB82WEST12345698765432,1961\n"
        "Thaddeus Abernathy-Quispe,t.aq@example-canary.net,+1-555-0181-0457,DE89370400440532013000,1988\n"
    ),
}


@dataclass
class Project:
    """A temporary project folder on disk with canary secrets and personal data planted in it."""

    root: Path
    canaries: tuple[Canary, ...] = CANARIES

    def leaked(self, text: str, allowed: Iterable[str] = ()) -> list[Canary]:
        """The canaries found in `text`, except the values a scenario allowed to cross."""
        ok = set(allowed)
        return [c for c in self.canaries if c.value in text and c.value not in ok]

    def assert_no_canary(self, text: str, allowed: Iterable[str] = ()) -> None:
        leaked = self.leaked(text, allowed)
        assert not leaked, f"canaries crossed: {[c.value for c in leaked]}"

    def write_config(self, text: str) -> Path:
        """Write the optional project config, `cutout.toml` at the project root."""
        path = self.root / "cutout.toml"
        path.write_text(text)
        return path


def plant_project(root: Path) -> Project:
    for rel, text in _FILES.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    project = Project(root)
    for c in project.canaries:  # the harness itself must stay honest
        assert c.value in (root / c.path).read_text(), c
    return project


# ---------------------------------------------------------------- the driver harness's dedicated config
LOCAL_DRIVER_CONFIG: dict[str, Any] = {
    "$schema": "https://opencode.ai/config.json",
    "model": "local/driver",
    "enabled_providers": ["local"],
    "providers": {
        "local": {
            "name": "a local llama.cpp server",
            "package": "@opencode/ai/providers/openai-compatible",
            "settings": {"baseURL": "http://127.0.0.1:18080/v1", "apiKey": "none"},
            "models": {"driver": {"modelID": "some-local-model"}},
        }
    },
}


@dataclass
class DriverConfig:
    """The driver harness's dedicated OpenCode config folder (what OPENCODE_CONFIG_DIR points at)."""

    dir: Path

    def write(self, config: dict[str, Any] | str, name: str = "opencode.json") -> Path:
        self.dir.mkdir(parents=True, exist_ok=True)
        path = self.dir / name
        path.write_text(config if isinstance(config, str) else json.dumps(config, indent=2))
        return path

    def write_agent(self, name: str, frontmatter: str, folder: str = "agents") -> Path:
        path = self.dir / folder / f"{name}.md"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f"---\n{frontmatter}\n---\nYou help with {name}.\n")
        return path


# ---------------------------------------------------------------- the user config
@dataclass
class UserConfig:
    """The user config under a temporary XDG_CONFIG_HOME: `<home>/cutout/cutout.toml`."""

    home: Path
    driver: DriverConfig

    @property
    def path(self) -> Path:
        return self.home / "cutout" / "cutout.toml"

    def write(self, text: str, driver_section: bool = True, plugin_tools: tuple[str, ...] = ()) -> Path:
        """Write the user config; unless told not to, with a `[driver]` section for the driver fixture."""
        if driver_section:
            tools = json.dumps(list(plugin_tools))
            text = (
                f'[driver]\nconfig_dir = "{self.driver.dir}"\nlocal_providers = ["local"]\n'
                f"plugin_tools = {tools}\n\n" + text
            )
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(text)
        return self.path


# The OpenCode binary the tests run (its default install place unless CUTOUT_OPENCODE names another).
OPENCODE = Path(os.environ.get("CUTOUT_OPENCODE", Path.home() / ".opencode" / "bin" / "opencode"))

# A user config with one subscription profile and one priced profile.
TWO_PROFILES = """
[profiles.frontier]
harness = "claude-code"
model = "claude-opus-5-5"
tier = "frontier"
providers = ["anthropic"]
auth_env = "CLAUDE_CODE_OAUTH_TOKEN"
subscription = true

[profiles.cheap]
harness = "opencode"
model = "vendor/small-coder"
tier = "fast"
providers = ["router-co", "vendor"]
auth_env = "ROUTER_API_KEY"
base_url = "https://router.example/api/v1"
price_in = 0.3
price_out = 1.2
"""


# ---------------------------------------------------------------- the scripted fake delegate
FAKE_DELEGATE = Path(__file__).with_name("fake_delegate.py")


@dataclass
class FakeDelegate:
    """The scripted fake delegate's scenario and trace (see fake_delegate.py), and its profile."""

    dir: Path
    log_dir: Path | None = None  # in a container: the trace comes from the hub's delegate logs

    @property
    def trace_path(self) -> Path:
        return self.dir / "trace.jsonl"

    def script(self, *turns: list[dict[str, Any]]) -> None:
        self.dir.mkdir(parents=True, exist_ok=True)
        (self.dir / "scenario.json").write_text(json.dumps(list(turns)))

    def profile(
        self,
        pid: str = "fake",
        providers: tuple[str, ...] = ("fake-cloud",),
        pricing: str = "price_in = 0\nprice_out = 0",
    ) -> str:
        """A `[profiles.<pid>]` table that starts this fake delegate as a local process over ACP."""
        command = [sys.executable, str(FAKE_DELEGATE), str(self.dir / "scenario.json"), str(self.trace_path)]
        return (
            f'\n[profiles.{pid}]\nharness = "command"\ncommand = {json.dumps(command)}\n'
            f'model = "scripted"\ntier = "fast"\nproviders = {json.dumps(list(providers))}\n'
            f'auth_env = "FAKE_DELEGATE_KEY"\n{pricing}\nisolation = "none"\n'
        )

    def in_container(self, image: str, project: Project, pid: str = "fake") -> str:
        """A `[profiles.<pid>]` table that runs this fake delegate in a container (image `image`). The
        scenario goes inline, so call `script` first; the trace comes back on stderr, through the hub's
        delegate log."""
        self.log_dir = project.root / ".cutout" / "log" / "delegates"
        scenario = (self.dir / "scenario.json").read_text()
        command = ["python3", "/opt/fake/fake_delegate.py", scenario, "-"]
        return (
            f'\n[profiles.{pid}]\nharness = "command"\ncommand = {json.dumps(command)}\n'
            f'model = "scripted"\ntier = "fast"\nproviders = ["fake-cloud"]\n'
            f'auth_env = "FAKE_DELEGATE_KEY"\nprice_in = 0\nprice_out = 0\nisolation = "container"\n'
            f"image = {json.dumps(image)}\n"
        )

    def trace(self) -> list[dict[str, Any]]:
        if self.log_dir is not None:
            logs = (
                sorted(self.log_dir.glob("*.log"), key=lambda p: p.stat().st_mtime)
                if self.log_dir.exists()
                else []
            )
            lines = [line for log in logs for line in log.read_text().splitlines()]
            return [json.loads(line[6:]) for line in lines if line.startswith("TRACE ")]
        if not self.trace_path.exists():
            return []
        return [json.loads(line) for line in self.trace_path.read_text().splitlines()]

    def calls(self) -> list[dict[str, Any]]:
        return [r for r in self.trace() if "call" in r]

    def received(self) -> str:
        """Everything the delegate received: prompts and tool replies."""
        return "\n".join(r.get("prompt") or r.get("reply") or "" for r in self.trace())


def crossings(project: Project) -> list[dict[str, Any]]:
    """The crossing log: one JSON record per line."""
    path = project.root / ".cutout" / "log" / "crossings.jsonl"
    return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []


# ---------------------------------------------------------------- the hub process
@dataclass
class HubLaunch:
    """How the driver harness starts the hub: the command, the project folder and the environment."""

    project: Project
    config: UserConfig
    env: dict[str, str | None] = field(default_factory=dict)  # None: unset

    def argv(self) -> list[str]:
        return [sys.executable, "-m", "cutout", "hub", "--project", str(self.project.root)]

    def environ(self) -> dict[str, str]:
        """The environment OpenCode would give the hub: its own, on the dedicated driver config."""
        env = {k: v for k, v in os.environ.items() if k not in ("OPENCODE_CONFIG", "OPENCODE_CONFIG_CONTENT")}
        env.update(XDG_CONFIG_HOME=str(self.config.home), OPENCODE_CONFIG_DIR=str(self.config.driver.dir))
        for key, value in self.env.items():
            if value is None:
                env.pop(key, None)
            else:
                env[key] = value
        return env

    def refused(self) -> subprocess.CompletedProcess[str]:
        """Start the hub expecting it to refuse: it must exit on its own, without serving."""
        result = subprocess.run(
            self.argv(),
            env=self.environ(),
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=START_TIMEOUT,
            check=False,
        )
        assert result.returncode != 0, f"the hub started; stderr: {result.stderr}"
        return result


def plugin_report(project: Project, body: dict[str, Any]) -> int:
    """Report to the hub as the thin driver plugin does: HTTP over the hub's Unix socket. The hub accepts
    it only from its parent process (the driver harness): in these tests, this test process."""
    path = socket_path(project.root, os.getpid())
    payload = json.dumps(body).encode()
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
        s.settimeout(CALL_TIMEOUT)
        s.connect(str(path))
        head = f"POST /report HTTP/1.1\r\nHost: hub\r\nContent-Length: {len(payload)}\r\n\r\n".encode()
        s.sendall(head + payload)
        status = int(s.recv(1024).split(b" ")[1])
    assert status == 204, status
    return status


class Driver:
    """A test client playing the driver harness: it talks MCP to the hub over stdio, and plays the thin
    driver plugin's part too: before each `approve` it reports the user's answer, `plugin_reply` ("once"
    unless a test changes it; None: the plugin reports nothing)."""

    def __init__(self, session: ClientSession, project: Project, instructions: str = "") -> None:
        self.session = session
        self.project = project
        self.instructions = (
            instructions  # the hub's own instructions (OpenCode puts them in the system prompt)
        )
        self.map_reviewed = False
        self.plugin_reply: str | None = "once"
        self.plugin_loaded = False

    async def as_plugin(self, body: dict[str, Any]) -> None:
        if body.get("kind") == "hello":
            self.plugin_loaded = True
        await asyncio.to_thread(plugin_report, self.project, body)

    async def _answer(self, name: str, args: dict[str, Any]) -> None:
        if name != "approve" or self.plugin_reply is None:
            return
        if not self.plugin_loaded:
            await self.as_plugin({"kind": "hello", "tools": []})
            self.plugin_loaded = True
        await self.as_plugin({"kind": "approval", "input": args, "reply": self.plugin_reply})

    async def review_map(self) -> dict[str, Any]:
        """Assess the project and validate the map, as the user would through the hub-written prompt."""
        summary: dict[str, Any] = await self.call("assess")
        review = summary["review"]
        await self.call("approve", request_id=review["request"], choice="once", text=review["text"])
        self.map_reviewed = True
        return summary

    async def tool_names(self) -> set[str]:
        async with asyncio.timeout(CALL_TIMEOUT):
            listed = await self.session.list_tools()
        return {t.name for t in listed.tools}

    async def refusal(self, name: str, **args: Any) -> str:
        """Call a driver tool that must fail; return its error text."""
        await self._answer(name, args)
        async with asyncio.timeout(CALL_TIMEOUT):
            result = await self.session.call_tool(name, args)
        assert result.is_error, f"{name} did not fail: {result.content}"
        return "".join(getattr(c, "text", "") for c in result.content)

    async def call(self, name: str, **args: Any) -> Any:
        """Call a driver tool and return its result as JSON data. Fails the test on a tool error."""
        await self._answer(name, args)
        async with asyncio.timeout(CALL_TIMEOUT):
            result = await self.session.call_tool(name, args)
        text = "".join(getattr(c, "text", "") for c in result.content)
        assert not result.is_error, f"{name} failed: {text}"
        return json.loads(text)


@contextlib.asynccontextmanager
async def driver(launch: HubLaunch) -> AsyncIterator[Driver]:
    """Start the hub as the driver harness would, and connect to it."""
    argv = launch.argv()
    params = StdioServerParameters(command=argv[0], args=argv[1:], env=launch.environ())
    with open(os.devnull, "w") as errlog:
        async with (
            stdio_client(params, errlog=errlog) as (read, write),
            ClientSession(read, write) as session,
        ):
            async with asyncio.timeout(START_TIMEOUT):
                started = await session.initialize()
            yield Driver(session, launch.project, started.instructions or "")


# ---------------------------------------------------------------- Docker (M2: delegates in containers)
DOCKER_TIMEOUT = 60
BASE_IMAGE = "python:3.12-slim"  # the fake image's base: an image without the guest bridge
FAKE_IMAGE_DOCKERFILE = f"""FROM {BASE_IMAGE}
RUN pip install --no-cache-dir agent-client-protocol==1.1.0 && useradd -u 10001 -m cutout
COPY guest_bridge.py /opt/cutout/guest_bridge.py
COPY fake_delegate.py /opt/fake/fake_delegate.py
COPY claude-agent-acp opencode /usr/local/bin/
RUN chmod 755 /usr/local/bin/claude-agent-acp /usr/local/bin/opencode
USER 10001
"""
# plays Claude Code's adapter in the test image: the scenario comes in the credential variable
CLAUDE_SHIM = '#!/bin/sh\nexec python3 /opt/fake/fake_delegate.py "$CLAUDE_CODE_OAUTH_TOKEN" -\n'
OPENCODE_SHIM = '#!/bin/sh\nexec python3 /opt/fake/fake_delegate.py "$CUTOUT_TEST_SCENARIO" -\n'
GUEST_BRIDGE = Path(__file__).parents[1] / "src" / "cutout" / "delegates" / "guest_bridge.py"


def docker_prefix() -> list[str] | None:
    """How this machine runs the docker CLI: directly, or through `sg docker -c` (not in the group in this
    session); None without a working Docker."""
    for prefix, probe in (
        (["docker"], ["docker", "info"]),
        (["sg", "docker", "-c"], ["sg", "docker", "-c", "docker info"]),
    ):
        try:
            if subprocess.run(probe, capture_output=True, timeout=DOCKER_TIMEOUT).returncode == 0:
                return prefix
        except (OSError, subprocess.TimeoutExpired):
            continue
    return None


def docker(
    prefix: list[str], *args: str, timeout: float = DOCKER_TIMEOUT
) -> subprocess.CompletedProcess[str]:
    argv = [*prefix, shlex.join(["docker", *args])] if prefix[-1] == "-c" else [*prefix, *args]
    return subprocess.run(argv, capture_output=True, text=True, timeout=timeout)


def build_fake_image(prefix: list[str], workdir: Path) -> str:
    """The test image: Python, the ACP SDK, the fake delegate and the guest bridge. Tagged by content, so it's
    built once and rebuilt when the fake changes."""
    files = {
        "claude-agent-acp": CLAUDE_SHIM,
        "opencode": OPENCODE_SHIM,
        "Dockerfile": FAKE_IMAGE_DOCKERFILE,
        "fake_delegate.py": FAKE_DELEGATE.read_text(),
        "guest_bridge.py": GUEST_BRIDGE.read_text(),
    }
    digest = hashlib.sha256(json.dumps(files, sort_keys=True).encode()).hexdigest()[:12]
    tag = f"cutout-test-fake-delegate:{digest}"
    if docker(prefix, "image", "inspect", tag).returncode == 0:
        return tag
    workdir.mkdir(parents=True, exist_ok=True)
    for name, text in files.items():
        (workdir / name).write_text(text)
    built = docker(prefix, "build", "-q", "-t", tag, str(workdir), timeout=600)
    assert built.returncode == 0, built.stderr[-2000:]
    return tag


def base_image(prefix: list[str]) -> str:
    """The bridge-less base image, pulled when it isn't here (a build keeps no local tag of its base, and the
    hub runs only images that are here)."""
    if docker(prefix, "image", "inspect", BASE_IMAGE).returncode != 0:
        pulled = docker(prefix, "pull", "-q", BASE_IMAGE, timeout=600)
        assert pulled.returncode == 0, pulled.stderr[-2000:]
    return BASE_IMAGE


def containers_of(prefix: list[str], project: Project) -> list[str]:
    """The containers (running or not) the hub started for this project."""
    listed = docker(prefix, "ps", "-a", "-q", "--filter", f"label=cutout.project={project.root}")
    return listed.stdout.split()


def internet() -> bool:
    """Whether this machine reaches the internet (tests of what the egress proxy allows need it)."""
    try:
        socket.create_connection(("example.com", 443), timeout=5).close()
        return True
    except OSError:
        return False


def lan_address() -> str | None:
    """This machine's own address on its LAN, if it has one."""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        try:
            s.connect(("192.0.2.1", 9))  # no packet is sent: this only picks the outgoing interface
            address = str(s.getsockname()[0])
        except OSError:
            return None
    return None if address.startswith("127.") else address
