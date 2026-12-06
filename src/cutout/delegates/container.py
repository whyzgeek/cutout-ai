"""Delegate containers (R9.1 to R9.4, R9.6): the foreign harness runs in Docker, with the hub's bridges as
the only ways out.

Each delegate gets its own container: `--network none`, a read-only root, no capabilities,
`no-new-privileges`, tmpfs `/work`, `/tmp` and home, and only its own credential variable (passed by name: the
value goes in the docker client's environment, never on a command line; Docker itself keeps it in the
container's config, as with any environment variable). The one host mount is a private folder of Unix sockets,
read-only: inside, the guest bridge (`guest_bridge.py`, part of every image) listens on loopback and forwards
each connection to a socket; on the host each socket is handled by the hub (a splice to the proxied-tools MCP
server, or the egress proxy). The container runs as the host user's uid, so it can open those sockets
(mode 700); nothing else of the host is shared. Images are never pulled at run time (`--pull never`).

The container and its sockets are removed when its session ends, every container of a hub when the hub stops,
and those of a hub that is gone (by its pid and start time) when the next hub starts.

"""

from __future__ import annotations

import asyncio
import contextlib
import os
import re
import secrets
import shlex
import shutil
import subprocess
import tempfile
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path

from cutout.delegates import guest_bridge

DOCKER_TIMEOUT = 60.0
GUEST_DIR = "/opt/cutout"  # where every image has guest_bridge.py
SOCKETS = "/run/cutout"  # the socket folder inside the container
HOME = "/home/cutout"
WORK = "/work"  # the delegate's empty working folder
BRIDGE_WAIT = 10.0  # seconds the container waits for its bridges to listen
READY = "/tmp/.cutout-bridges"  # the guest bridge creates it once every listener is up
SOCKET_FOLDER = re.compile(r"cutout-(\d+)-(\d+)-[A-Za-z0-9_]+")  # cutout-<hub pid>-<hub start>-<random>
CONNECT_TIMEOUT = 10.0

Handler = Callable[[asyncio.StreamReader, asyncio.StreamWriter], Awaitable[None]]


class ContainerError(RuntimeError):
    """Containers can't be used: nothing is delegated (R9.6). The message says why."""


@dataclass(frozen=True)
class Bridge:
    """One way out: each connection to `port` on the container's loopback is handled on the host by
    `handle`."""

    name: str
    port: int
    handle: Handler = field(compare=False)
    proxy: bool = False  # the egress proxy: the harness gets it as HTTPS_PROXY / HTTP_PROXY

    @classmethod
    def to_loopback(cls, name: str, port: int) -> Bridge:
        """Spliced to the same port on the host's loopback (the hub's own servers)."""

        async def handle(r: asyncio.StreamReader, w: asyncio.StreamWriter) -> None:
            try:
                ur, uw = await asyncio.wait_for(asyncio.open_connection("127.0.0.1", port), CONNECT_TIMEOUT)
            except (OSError, TimeoutError):
                w.close()
                return
            await guest_bridge.splice(r, w, ur, uw)

        return cls(name, port, handle)


@dataclass(frozen=True)
class Launch:
    """How to start the harness in its container: the docker client's argv and environment."""

    argv: list[str]
    env: dict[str, str]


def hub_id(pid: int) -> str | None:
    """A process's identity that survives pid reuse: its pid and its start time (Linux), or None if it's
    gone."""
    try:
        stat = Path(f"/proc/{pid}/stat").read_text()
    except OSError:
        return None
    start = stat.rpartition(")")[2].split()[19]  # field 22, counted after the command name
    return f"{pid}-{start}"


@dataclass
class Containers:
    docker: list[str]  # the docker CLI (e.g. ["docker"], or ["sg", "docker", "-c"])
    project: Path
    memory: str
    pids: int
    hub: str = field(default_factory=lambda: hub_id(os.getpid()) or str(os.getpid()))
    socket_base: Path | None = None  # where the socket folders go (default: the user's runtime folder)

    # ------------------------------------------------------------ checks (fail closed)
    def check(self, image: str, hint: str = "build it first") -> None:
        """Docker works and the image is there; otherwise ContainerError with the reason (and `hint` for a
        missing image). Blocking: call it in a thread."""
        if self._docker(["version", "--format", "{{.Server.Version}}"]).returncode != 0:
            raise ContainerError(
                f"Docker isn't available (`{shlex.join(self.docker)}`): nothing can be delegated without a "
                "container"
            )
        if self._docker(["image", "inspect", image]).returncode != 0:
            raise ContainerError(f"the image {image!r} isn't there: {hint}")

    # ------------------------------------------------------------ one delegate's container
    @contextlib.asynccontextmanager
    async def launch(
        self,
        key: str,
        image: str,
        argv: list[str],
        credential: str,
        bridges: list[Bridge],
        env: dict[str, str] | None = None,
    ) -> AsyncIterator[Launch]:
        """Start the bridges and yield how to run `argv` in a new container; remove the container, the
        bridges and their open connections on the way out, whatever happened."""
        name = f"cutout-{key}-{secrets.token_hex(4)}"
        base = str(self.socket_base) if self.socket_base is not None else _short_tmp()
        sockets = Path(tempfile.mkdtemp(prefix=f"cutout-{self.hub}-", dir=base))
        servers: list[asyncio.Server] = []
        open_writers: set[asyncio.StreamWriter] = set()
        try:
            sockets.chmod(0o700)
            for bridge in bridges:
                path = sockets / f"{bridge.name}.sock"
                handler = _tracked(bridge.handle, open_writers)
                servers.append(await asyncio.start_unix_server(handler, path=str(path)))
                path.chmod(0o600)
            run = self._run_argv(name, image, argv, credential, bridges, sockets, env or {})
            yield Launch(run, _client_env(credential))
        finally:
            for server in servers:
                server.close()
            for writer in list(open_writers):
                writer.close()
            shutil.rmtree(sockets, ignore_errors=True)
            await asyncio.shield(asyncio.to_thread(self._remove, ["--filter", f"name=^{name}$"]))

    def _run_argv(
        self,
        name: str,
        image: str,
        argv: list[str],
        credential: str,
        bridges: list[Bridge],
        sockets: Path,
        env: dict[str, str],
    ) -> list[str]:
        run = [
            "run", "--rm", "-i", "--pull", "never", "--name", name,
            "--label", f"cutout.project={self.project}", "--label", f"cutout.hub={self.hub}",
            "--network", "none", "--read-only", "--cap-drop", "ALL",
            "--security-opt", "no-new-privileges:true", "--user", f"{os.getuid()}:{os.getgid()}",
            "--pids-limit", str(self.pids), "--memory", self.memory,
            "--tmpfs", "/tmp:rw,size=512m,mode=1777", "--tmpfs", f"{WORK}:rw,size=2g,mode=1777",
            "--tmpfs", f"{HOME}:rw,size=512m,mode=1777",
            "-e", f"HOME={HOME}", "-e", "LANG=C.UTF-8", "-e", credential,
            "-w", WORK,
        ]  # fmt: skip
        for var, value in env.items():  # the adapter's settings; never a secret (those go by name only)
            run += ["-e", f"{var}={value}"]
        for proxy in (
            b for b in bridges if b.proxy
        ):  # the harness's own traffic; the hub's bridges stay direct
            url = f"http://127.0.0.1:{proxy.port}"
            for var in ("HTTPS_PROXY", "HTTP_PROXY", "https_proxy", "http_proxy"):
                run += ["-e", f"{var}={url}"]
            run += ["-e", "NO_PROXY=127.0.0.1,localhost", "-e", "no_proxy=127.0.0.1,localhost"]
        if bridges:
            run += ["-v", f"{sockets}:{SOCKETS}:ro"]  # connecting to a socket needs no write access
        return self._cli([*run, image, "sh", "-c", _start_script(bridges) + "exec " + shlex.join(argv)])

    # ------------------------------------------------------------ cleanup
    def remove_mine(self) -> None:
        """Remove every container this hub started (at the hub's exit)."""
        self._remove(
            ["--filter", f"label=cutout.project={self.project}", "--filter", f"label=cutout.hub={self.hub}"]
        )

    def remove_stale(self) -> None:
        """Remove this project's containers, and any socket folders, left by hubs that are gone (at the hub's
        start). A hub is gone when no process has its pid and start time."""
        listed = self._docker(
            [
                "ps", "-a", "--filter", f"label=cutout.project={self.project}",
                "--format", '{{.ID}} {{.Label "cutout.hub"}}',
            ]
        )  # fmt: skip
        stale = [
            cid for cid, _, hub in (line.partition(" ") for line in listed.stdout.splitlines()) if _gone(hub)
        ]
        if stale:
            self._docker(["rm", "-f", *stale])
        base = Path(_short_tmp() or tempfile.gettempdir())
        for folder in base.glob("cutout-*-*-*"):
            named = SOCKET_FOLDER.fullmatch(folder.name)
            with contextlib.suppress(OSError):
                mine = folder.is_dir() and folder.stat().st_uid == os.getuid()
                if named and mine and _gone(f"{named[1]}-{named[2]}"):
                    shutil.rmtree(folder, ignore_errors=True)

    def _remove(self, filters: list[str]) -> None:
        listed = self._docker(["ps", "-a", "-q", *filters])
        if listed.stdout.split():
            self._docker(["rm", "-f", *listed.stdout.split()])

    # ------------------------------------------------------------ the docker CLI
    def _cli(self, args: list[str]) -> list[str]:
        return docker_argv(self.docker, args)

    def _docker(self, args: list[str]) -> subprocess.CompletedProcess[str]:
        return docker_run(self.docker, args)


def docker_argv(docker: list[str], args: list[str]) -> list[str]:
    """The docker CLI call. Wrappers ending in `-c` (e.g. `sg docker -c`) take the whole command as one
    string."""
    if docker[-1] == "-c":
        return [*docker, shlex.join(["docker", *args])]
    return [*docker, *args]


def docker_run(
    docker: list[str], args: list[str], timeout: float = DOCKER_TIMEOUT
) -> subprocess.CompletedProcess[str]:
    """Run the docker CLI; a missing CLI or a timeout is a failed run, not an exception."""
    try:
        return subprocess.run(docker_argv(docker, args), capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired) as e:
        return subprocess.CompletedProcess(args, 127, "", str(e))


CLIENT_ENV = ("PATH", "HOME", "USER", "LOGNAME", "LANG", "XDG_RUNTIME_DIR")


def _client_env(credential: str) -> dict[str, str]:
    """What the docker client needs (its own settings, `DOCKER_*`) and the credential to pass in by name;
    nothing else of the hub's environment."""
    keep = {k: v for k, v in os.environ.items() if k in CLIENT_ENV or k.startswith("DOCKER_")}
    if credential in os.environ:
        keep[credential] = os.environ[credential]
    return keep


def _start_script(bridges: list[Bridge]) -> str:
    """Start the guest bridge and wait until it listens; without it the harness never starts (exit 97)."""
    if not bridges:
        return ""
    specs = " ".join(f"{SOCKETS}/{b.name}.sock:127.0.0.1:{b.port}" for b in bridges)
    return (
        f"python3 {GUEST_DIR}/guest_bridge.py --ready {READY} {specs} & "
        f"for _ in $(seq {int(BRIDGE_WAIT * 20)}); do [ -e {READY} ] && break; sleep 0.05; done; "
        f"[ -e {READY} ] || {{ echo 'cutout: the bridges did not start' >&2; exit 97; }}; "
    )


def _tracked(handle: Handler, open_writers: set[asyncio.StreamWriter]) -> Handler:
    """Keep each open connection, so the bridge can close them all when the session ends."""

    async def handler(r: asyncio.StreamReader, w: asyncio.StreamWriter) -> None:
        open_writers.add(w)
        try:
            await handle(r, w)
        finally:
            open_writers.discard(w)

    return handler


def _short_tmp() -> str | None:
    """Unix socket paths are limited to about 108 bytes: keep the folder short."""
    base = os.environ.get("XDG_RUNTIME_DIR") or "/tmp"
    return base if os.path.isdir(base) else None


def _gone(hub: str) -> bool:
    pid, _, _ = hub.partition("-")
    return not pid.isdigit() or hub_id(int(pid)) != hub
