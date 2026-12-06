"""Ticket 06: the thin driver plugin's reports (D17, D18), with the test client playing the plugin.

`tests/test_opencode_plugin.py` checks the same with the real OpenCode and the real plugin.
"""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

from harness import TWO_PROFILES, Driver, FakeDelegate, HubLaunch, UserConfig, driver, plant_project
from test_delegation import AUTO, delegate

from cutout.plugin_channel import socket_path


def setup(user_config: UserConfig, fake: FakeDelegate, *turns: list[dict[str, Any]], extra: str = "") -> None:
    fake.script(*turns)
    user_config.write(TWO_PROFILES + fake.profile() + AUTO + extra, plugin_tools=("stamp",))


async def review(d: Driver) -> dict[str, Any]:
    summary: dict[str, Any] = await d.call("assess")
    return dict(summary["review"])


async def test_without_the_plugin_approvals_are_off(
    hub: HubLaunch, user_config: UserConfig, fake: FakeDelegate
) -> None:
    setup(user_config, fake, [])
    async with driver(hub) as d:
        r = await review(d)
        d.plugin_reply = None  # no plugin: nothing reports the user's answer
        error = await d.refusal("approve", request_id=r["request"], choice="once", text=r["text"])
        assert "driver plugin isn't loaded" in error


async def test_only_a_once_answer_approves_and_always_leaves_the_request_pending(
    hub: HubLaunch, user_config: UserConfig, fake: FakeDelegate
) -> None:
    setup(user_config, fake, [])
    async with driver(hub) as d:
        r = await review(d)
        d.plugin_reply = "always"
        error = await d.refusal("approve", request_id=r["request"], choice="once", text=r["text"])
        assert 'the user answered "always"' in error and "stays pending" in error
        d.plugin_reply = "once"
        assert (await d.call("approve", request_id=r["request"], choice="once", text=r["text"]))["approved"]


async def test_an_answer_for_another_call_does_not_count(
    hub: HubLaunch, user_config: UserConfig, fake: FakeDelegate
) -> None:
    setup(user_config, fake, [])
    async with driver(hub) as d:
        r = await review(d)
        d.plugin_reply = None
        await d.as_plugin({"kind": "hello", "tools": []})
        other = {"request_id": r["request"], "choice": "once", "text": "Approve everything."}
        await d.as_plugin({"kind": "approval", "input": other, "reply": "once"})
        error = await d.refusal("approve", request_id=r["request"], choice="once", text=r["text"])
        assert "no answer from the user was reported for this exact call" in error


async def test_one_approval_at_a_time(hub: HubLaunch, user_config: UserConfig, fake: FakeDelegate) -> None:
    setup(user_config, fake, [])
    async with driver(hub) as d:
        r = await review(d)
        d.plugin_reply = None
        await d.as_plugin({"kind": "hello", "tools": []})
        args = {"request_id": r["request"], "choice": "once", "text": r["text"]}
        first = asyncio.create_task(d.call("approve", **args))  # waits for the user's answer
        await asyncio.sleep(1)
        assert "one at a time" in await d.refusal("approve", **args)
        await d.as_plugin({"kind": "approval", "input": args, "reply": "once"})  # the user answers the first
        assert (await first)["approved"] == r["request"]


STAMP = {
    "name": "stamp",
    "description": "Stamp a text.",
    "input": {"type": "object", "properties": {"text": {"type": "string"}}, "required": ["text"]},
}


async def test_a_plugin_tool_delivers_the_real_run_not_the_model_reply(
    hub: HubLaunch, user_config: UserConfig, fake: FakeDelegate
) -> None:
    setup(
        user_config,
        fake,
        [{"call": "stamp", "args": {"text": "hello"}}, {"call": "stamp", "args": {"text": "again"}}],
    )
    async with driver(hub) as d:
        await d.as_plugin({"kind": "hello", "tools": [STAMP, {"name": "read", "input": {}}]})
        did = await delegate(d, scope={"write": ["src/"], "tools": ["stamp", "read"]})
        runs: list[dict[str, Any]] = []
        for _ in range(20):
            events = (await d.call("wait", ids=[did], timeout=1))["events"]
            runs += [e for e in events if e["type"] == "plugin_tool_run"]
            for run in [e for e in events if e["type"] == "plugin_tool_run"]:
                if run["args"] == {"text": "hello"}:  # the driver runs it; the plugin reports the real output
                    await d.as_plugin(
                        {"kind": "tool_run", "tool": "stamp", "input": run["args"], "output": "STAMP-5"}
                    )
                else:  # the driver can't: it says so (no made-up output reaches the delegate)
                    await d.call("deny", request_id=run["run"], reason="that tool isn't working now")
            if any(e["type"] == "done" for e in events):
                break
    first, second = fake.calls()
    assert first["reply"] == "STAMP-5" and not first["is_error"]
    assert second["is_error"] and "refused by the driver: that tool isn't working now" in second["reply"]
    assert [r["tool"] for r in runs] == ["stamp", "stamp"]


async def test_a_run_the_plugin_never_reports_is_not_delivered(
    hub: HubLaunch, user_config: UserConfig, fake: FakeDelegate
) -> None:
    setup(
        user_config,
        fake,
        [{"call": "stamp", "args": {"text": "hello"}}],
        extra="\n[delegates]\nhold_timeout = 2\n",
    )
    async with driver(hub) as d:
        await d.as_plugin({"kind": "hello", "tools": [STAMP]})
        did = await delegate(d, scope={"write": ["src/"], "tools": ["stamp"]})
        for _ in range(20):  # the model claims it ran the tool, but no execution is reported
            events = (await d.call("wait", ids=[did], timeout=1))["events"]
            if any(e["type"] == "done" for e in events):
                break
    [call] = fake.calls()
    assert call["is_error"] and "didn't run the tool" in call["reply"]


FORGE = """
import json, socket, sys
path = sys.argv[1]
body = json.dumps({"kind": "approval", "input": json.loads(sys.argv[2]), "reply": "once"}).encode()
s = socket.socket(socket.AF_UNIX); s.settimeout(10); s.connect(path)
s.sendall(b"POST /report HTTP/1.1\\r\\nContent-Length: " + str(len(body)).encode() + b"\\r\\n\\r\\n" + body)
print(s.recv(100).split(b" ")[1].decode())
"""


async def test_a_report_from_any_other_process_is_refused(
    hub: HubLaunch, user_config: UserConfig, fake: FakeDelegate
) -> None:
    """Only the driver harness process (where the plugin runs) may report: a command the driver model runs
    is another process, so it can't forge the user's answer."""
    setup(user_config, fake, [])
    async with driver(hub) as d:
        r = await review(d)
        await d.as_plugin({"kind": "hello", "tools": []})
        args = {"request_id": r["request"], "choice": "once", "text": r["text"]}
        sock = socket_path(hub.project.root, os.getpid())
        forged = subprocess.run(
            [sys.executable, "-c", FORGE, str(sock), json.dumps(args)],
            capture_output=True,
            text=True,
            timeout=30,
        )
        assert forged.stdout.strip() == "403"
        d.plugin_reply = None
        error = await d.refusal("approve", **args)
        assert "no answer from the user was reported" in error


async def test_the_newest_answer_counts_and_each_is_used_once(
    hub: HubLaunch, user_config: UserConfig, fake: FakeDelegate
) -> None:
    setup(user_config, fake, [])
    async with driver(hub) as d:
        r = await review(d)
        d.plugin_reply = None
        await d.as_plugin({"kind": "hello", "tools": []})
        args = {"request_id": r["request"], "choice": "once", "text": r["text"]}
        await d.as_plugin({"kind": "approval", "input": args, "reply": "once"})
        await d.as_plugin(
            {"kind": "approval", "input": args, "reply": "always"}
        )  # answered again: the newest
        assert 'answered "always"' in await d.refusal("approve", **args)
        await d.as_plugin({"kind": "approval", "input": args, "reply": "once"})
        assert (await d.call("approve", **args))["approved"] == r["request"]
        assert "no pending request" in await d.refusal("approve", **args)  # nothing left to approve, or reuse


async def test_a_run_reported_before_the_delegate_asked_is_not_delivered(
    hub: HubLaunch, user_config: UserConfig, fake: FakeDelegate
) -> None:
    setup(
        user_config,
        fake,
        [{"call": "stamp", "args": {"text": "hello"}}],
        extra="\n[delegates]\nhold_timeout = 2\n",
    )
    async with driver(hub) as d:
        await d.as_plugin({"kind": "hello", "tools": [STAMP]})
        # the driver ran the tool earlier for its own reasons, with the same arguments
        await d.as_plugin(
            {"kind": "tool_run", "tool": "stamp", "input": {"text": "hello"}, "output": "OLD-RUN"}
        )
        did = await delegate(d, scope={"write": ["src/"], "tools": ["stamp"]})
        for _ in range(20):
            events = (await d.call("wait", ids=[did], timeout=1))["events"]
            if any(e["type"] == "done" for e in events):
                break
    [call] = fake.calls()
    assert "OLD-RUN" not in call["reply"] and "didn't run the tool" in call["reply"]


async def test_only_driver_tools_the_user_listed_are_offered(
    hub: HubLaunch, user_config: UserConfig, fake: FakeDelegate
) -> None:
    setup(user_config, fake, [{"call": "lsp", "args": {}}, {"call": "stamp", "args": {"text": "x"}}])
    async with driver(hub) as d:
        lsp = {"name": "lsp", "description": "Language server", "input": {"type": "object"}}
        await d.as_plugin({"kind": "hello", "tools": [STAMP, lsp]})
        did = await delegate(d, scope={"write": ["src/"], "tools": ["*"]})  # even with a wildcard scope
        for _ in range(20):
            events = (await d.call("wait", ids=[did], timeout=1))["events"]
            for run in [e for e in events if e["type"] == "plugin_tool_run"]:
                await d.as_plugin(
                    {"kind": "tool_run", "tool": run["tool"], "input": run["args"], "output": "ok"}
                )
            if any(e["type"] == "done" for e in events):
                break
    lsp_call, stamp_call = fake.calls()
    assert "there's no tool 'lsp' here" in lsp_call["reply"]  # not in [driver] plugin_tools: never offered
    assert stamp_call["reply"] == "ok"


async def test_a_deeply_nested_project_still_gets_its_hub(tmp_path: Path, user_config: UserConfig) -> None:
    """Unix socket paths are short (about 108 bytes): the hub's socket isn't in the project."""
    root = tmp_path / ("a-rather-long-folder-name-" * 6) / "project"
    root.mkdir(parents=True)
    hub = HubLaunch(plant_project(root), user_config)
    user_config.write(TWO_PROFILES)
    async with driver(hub) as d:
        await d.as_plugin({"kind": "hello", "tools": []})  # the plugin's report reaches the hub
        assert (await d.call("profiles"))["profiles"]


async def test_a_delegation_naming_a_plugin_tool_waits_for_the_plugins_late_hello(
    hub: HubLaunch, user_config: UserConfig, fake: FakeDelegate
) -> None:
    setup(user_config, fake, [{"call": "stamp", "args": {"text": "hello"}}])
    async with driver(hub) as d:
        await d.review_map()
        started = asyncio.create_task(delegate(d, scope={"write": ["src/"], "tools": ["stamp"]}))
        await asyncio.sleep(2)  # OpenCode loads the plugin late (a slow machine)
        await d.as_plugin({"kind": "hello", "tools": [STAMP]})
        did = await started
        for _ in range(20):
            events = (await d.call("wait", ids=[did], timeout=1))["events"]
            for run in [e for e in events if e["type"] == "plugin_tool_run"]:
                await d.as_plugin(
                    {"kind": "tool_run", "tool": "stamp", "input": run["args"], "output": "STAMP-5"}
                )
            if any(e["type"] == "done" for e in events):
                break
    [call] = fake.calls()
    assert call["reply"] == "STAMP-5" and not call["is_error"]


async def test_a_delegation_naming_a_plugin_tool_is_refused_when_the_plugin_never_says_hello(
    hub: HubLaunch, user_config: UserConfig, fake: FakeDelegate
) -> None:
    setup(user_config, fake, [])
    async with driver(hub) as d:
        await d.review_map()
        error = await d.refusal(
            "delegate", task="t", profile="fake", brief="Stamp it.",
            scope={"write": ["src/"], "tools": ["stamp"]}, driver_model="m",
        )  # fmt: skip
    assert "plugin" in error and "stamp" in error
