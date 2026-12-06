"""Ticket 11: the driver harness's own MCP servers, relayed to delegates (R5.1)."""

from __future__ import annotations

import copy
import json
import sys
from pathlib import Path
from typing import Any

from harness import (
    LOCAL_DRIVER_CONFIG,
    TWO_PROFILES,
    DriverConfig,
    FakeDelegate,
    HubLaunch,
    UserConfig,
    driver,
)
from test_delegation import AUTO, delegate, wait_done

FAKE_MCP = str(Path(__file__).with_name("fake_mcp.py"))


def with_server(
    driver_config: DriverConfig, mcp_log: Path, command: list[str] | None = None, **rules: Any
) -> None:
    config = copy.deepcopy(LOCAL_DRIVER_CONFIG)
    server = {
        "type": "local",
        "command": command or [sys.executable, FAKE_MCP],
        "environment": {"FAKE_MCP_LOG": str(mcp_log), "FAKE_MCP_KEY": "{env:LOOKUP_KEY}"},
    }
    config["mcp"] = {"servers": {"lookup": server, "cutout": {"type": "local", "command": ["cutout", "hub"]}}}
    config.update(rules)
    driver_config.write(config)


def call(tool: str, **args: Any) -> dict[str, Any]:
    return {"call": tool, "args": args}


def setup(user_config: UserConfig, fake: FakeDelegate, calls: list[dict[str, Any]]) -> None:
    fake.script(calls)
    user_config.write(TWO_PROFILES + fake.profile() + AUTO)


def received(mcp_log: Path) -> list[dict[str, Any]]:
    return [json.loads(line) for line in mcp_log.read_text().splitlines()] if mcp_log.exists() else []


SCOPE = {"write": ["src/"], "tools": ["lookup_echo", "lookup_secret_note", "lookup_whoami"]}


async def test_a_driver_mcp_tool_is_callable_with_the_server_environment(
    hub: HubLaunch, user_config: UserConfig, driver_config: DriverConfig, fake: FakeDelegate, mcp_log: Path
) -> None:
    with_server(driver_config, mcp_log)
    hub.env["LOOKUP_KEY"] = "key-from-the-driver-env"
    setup(user_config, fake, [call("lookup_echo", text="hi"), call("lookup_whoami")])
    async with driver(hub) as d:
        await wait_done(d, [await delegate(d, scope=SCOPE)])
    echo, whoami = fake.calls()
    assert not echo["is_error"] and echo["reply"] == "echo: hi"
    assert whoami["reply"] == "key-from-the-driver-env"


async def test_arguments_are_mapped_back_and_results_get_stand_ins(
    hub: HubLaunch, user_config: UserConfig, driver_config: DriverConfig, fake: FakeDelegate, mcp_log: Path
) -> None:
    with_server(driver_config, mcp_log)
    calls = [call("lookup_secret_note"), call("lookup_echo", text="{{match:CUTOUT_SECRET_\\d+}}")]
    setup(user_config, fake, calls)
    async with driver(hub) as d:
        await wait_done(d, [await delegate(d, scope=SCOPE)])
    hub.project.assert_no_canary(fake.received())
    note, echo = fake.calls()
    assert "CUTOUT_SECRET_" in note["reply"]
    assert (
        received(mcp_log)[1]["args"]["text"] == "sk-cutout-canary-3f9a1c7e5b2d4086a1e9"
    )  # the real key, locally
    assert echo["reply"].startswith("echo: CUTOUT_SECRET_")  # and the placeholder again on the way out


async def test_tools_outside_the_scope_become_requests(
    hub: HubLaunch, user_config: UserConfig, driver_config: DriverConfig, fake: FakeDelegate, mcp_log: Path
) -> None:
    with_server(driver_config, mcp_log)
    setup(user_config, fake, [call("lookup_whoami")])
    async with driver(hub) as d:
        await wait_done(
            d, [await delegate(d, scope={**SCOPE, "tools": ["lookup_echo"]})]
        )  # the helper says no
    [refused] = fake.calls()
    assert refused["is_error"] and "refused by the user" in refused["reply"]
    assert received(mcp_log) == []


async def test_the_driver_harness_rules_apply_to_its_mcp_tools(
    hub: HubLaunch, user_config: UserConfig, driver_config: DriverConfig, fake: FakeDelegate, mcp_log: Path
) -> None:
    with_server(
        driver_config, mcp_log, permissions=[{"action": "lookup_echo", "resource": "*", "effect": "deny"}]
    )
    setup(user_config, fake, [call("lookup_echo", text="hi")])
    async with driver(hub) as d:
        await wait_done(d, [await delegate(d, scope=SCOPE)])
    [refused] = fake.calls()
    assert refused["is_error"] and "the driver harness's own permissions deny" in refused["reply"]


async def test_a_server_that_fails_to_start_is_reported(
    hub: HubLaunch, user_config: UserConfig, driver_config: DriverConfig, fake: FakeDelegate, mcp_log: Path
) -> None:
    with_server(driver_config, mcp_log, command=["/nonexistent/mcp-server"])
    setup(user_config, fake, [])
    async with driver(hub) as d:
        await d.review_map()
        args = {"task": "t", "profile": "fake", "brief": "b", "scope": SCOPE, "driver_model": "m"}
        error = await d.refusal("delegate", **args)
    assert "MCP server 'lookup' didn't start" in error


async def test_a_server_the_user_disabled_is_not_relayed(
    hub: HubLaunch, user_config: UserConfig, driver_config: DriverConfig, fake: FakeDelegate, mcp_log: Path
) -> None:
    with_server(driver_config, mcp_log)
    config = json.loads((driver_config.dir / "opencode.json").read_text())
    config["mcp"]["servers"]["lookup"]["disabled"] = True
    driver_config.write(config)
    setup(user_config, fake, [call("lookup_echo", text="hi")])
    async with driver(hub) as d:
        await wait_done(d, [await delegate(d, scope=SCOPE)])
    [refused] = fake.calls()
    assert refused["is_error"] and received(mcp_log) == []
