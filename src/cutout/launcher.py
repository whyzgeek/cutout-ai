"""The `cutout` launcher (architecture §5.4): OpenCode on the driver's own config, in the current project.

Before handing over it checks the driver config (local models only, R9.7) and that the hub starts and lists
its tools: OpenCode doesn't report an MCP server that failed to start, and the driver model would only say the
tools aren't there (M0 check 4). Then it replaces itself with OpenCode, on `OPENCODE_CONFIG_DIR` (which
replaces the user's global config) and its own data folder (`<data>/cutout/opencode`, so the user's stored
cloud credentials aren't there). Arguments after `cutout` go to OpenCode.
"""

from __future__ import annotations

import asyncio
import os
import shutil
import sys
from pathlib import Path

from mcp import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client

from cutout import config, driver_check

HUB_CHECK_TIMEOUT = 90.0
NEEDED = {"assess", "delegate", "wait", "approve"}  # a hub without these isn't the hub


class LaunchError(RuntimeError):
    """The launcher can't hand over; the message says why and what to do."""


def environment(cfg: config.Config) -> dict[str, str]:
    """OpenCode's environment: the driver config, its own data folder, no other OpenCode config."""
    env = {k: v for k, v in os.environ.items() if k not in ("OPENCODE_CONFIG", "OPENCODE_CONFIG_CONTENT")}
    data = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share") / "cutout"
    (data / "opencode").mkdir(parents=True, exist_ok=True)
    env.update(OPENCODE_CONFIG_DIR=str(Path(cfg.driver.config_dir).expanduser()), XDG_DATA_HOME=str(data))
    return env


def preflight(project: Path) -> dict[str, str]:
    """Everything the launch needs, checked; returns OpenCode's environment."""
    try:
        cfg = config.load(project)
        env = environment(cfg)
        driver_check.check(cfg.driver, env)
    except config.ConfigError as e:
        raise LaunchError(
            f"{e}\n(`cutout init` writes the driver config; `cutout doctor` checks the rest)"
        ) from None
    tools = asyncio.run(_hub_tools(project, env))
    missing = NEEDED - tools
    if missing:
        raise LaunchError(f"the hub started but lacks {sorted(missing)}")
    return env


async def _hub_tools(project: Path, env: dict[str, str]) -> set[str]:
    params = StdioServerParameters(
        command=sys.executable, args=["-m", "cutout", "hub"], env=env, cwd=str(project)
    )
    try:
        async with asyncio.timeout(HUB_CHECK_TIMEOUT):
            async with stdio_client(params) as (read, write), ClientSession(read, write) as session:
                await session.initialize()
                return {t.name for t in (await session.list_tools()).tools}
    except Exception as e:  # the hub refused or died: its own message is on its stderr, shown to the user
        raise LaunchError(f"the hub didn't start ({type(e).__name__}); see its message above") from None


def opencode() -> str:
    found = shutil.which("opencode") or str(Path.home() / ".opencode" / "bin" / "opencode")
    if not Path(found).exists():
        raise LaunchError("OpenCode isn't installed (https://opencode.ai)")
    return found


def launch(project: Path, args: list[str]) -> int:
    env = preflight(project)
    binary = opencode()
    os.chdir(project)
    os.execve(binary, [binary, *args], env)  # hands the terminal to OpenCode; its exit code is ours
    return 0  # not reached
