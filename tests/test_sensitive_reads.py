"""A delegate reads a `sensitive` file only after the user approves it: the request shows what would cross
(stand-ins in place of the values the detectors know; the other words as they are). Its commands don't see the
file either, unless the user allowed reading it for the task ("always")."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from harness import Driver, DriverConfig, FakeDelegate, HubLaunch, UserConfig, crossings, driver
from test_budgets import events_until
from test_delegation import delegate, setup, wait_done
from test_mcp_relay import received, with_server

NOTE = "Portal key: AKIAZ7CUTOUTCANARY01\nReports recurring panic attacks since the custody hearing.\n"
SCOPE = {"write": ["src/"], "read": ["records/"], "commands": ["cat *"]}
READ = {"call": "read", "args": {"filePath": "records/note.txt"}}
CAT = {"call": "bash", "args": {"command": "cat records/note.txt", "description": "test"}}


async def protect(hub: HubLaunch, d: Driver) -> None:
    (hub.project.root / "records").mkdir(exist_ok=True)
    (hub.project.root / "records" / "note.txt").write_text(NOTE)
    await d.review_map()
    await d.call("classify", paths=["records/"], to="sensitive")


async def request_for(d: Driver, did: str) -> dict[str, Any]:
    [request] = [e for e in await events_until(d, did, {"request"}) if e["type"] == "request"]
    return request


async def test_reading_a_sensitive_file_asks_the_user_and_shows_what_would_cross(
    hub: HubLaunch, user_config: UserConfig, fake: FakeDelegate
) -> None:
    setup(user_config, fake, [READ, {"say": "done"}])
    async with driver(hub) as d:
        await protect(hub, d)
        did = await delegate(d, task="t", scope=SCOPE)
        request = await request_for(d, did)
        assert "records/note.txt" in request["text"] and "sensitive" in request["text"]
        assert "panic attacks" in request["text"]  # the words that would cross, for the user to judge
        hub.project.assert_no_canary(request["text"])  # with stand-ins, as it would cross
        assert fake.calls() == []  # held until the user answers
        await d.call("approve", request_id=request["request"], choice="once", text=request["text"])
        await wait_done(d, [did])
    [call] = fake.calls()
    assert not call["is_error"] and "panic attacks" in call["reply"]
    hub.project.assert_no_canary(call["reply"])


async def test_a_declined_read_sends_nothing(
    hub: HubLaunch, user_config: UserConfig, fake: FakeDelegate
) -> None:
    setup(user_config, fake, [READ, {"say": "done"}])
    async with driver(hub) as d:
        await protect(hub, d)
        await wait_done(d, [await delegate(d, task="t", scope=SCOPE)])  # it denies every request
    [call] = fake.calls()
    assert call["is_error"] and "panic" not in fake.received()


async def test_commands_see_a_sensitive_file_only_after_always(
    hub: HubLaunch, user_config: UserConfig, fake: FakeDelegate
) -> None:
    setup(user_config, fake, [CAT, {"say": "done"}])
    async with driver(hub) as d:
        await protect(hub, d)
        await wait_done(d, [await delegate(d, task="t", scope=SCOPE)])
        hidden = fake.calls()[0]
        assert "panic" not in hidden["reply"]  # masked in the sandbox
        fake.script([READ, CAT, {"say": "done"}])  # the next delegate
        did = await delegate(d, task="t", scope=SCOPE)
        request = await request_for(d, did)
        await d.call("approve", request_id=request["request"], choice="always", text=request["text"])
        await wait_done(d, [did])
    seen = fake.calls()[-1]
    assert "panic attacks" in seen["reply"]
    hub.project.assert_no_canary(seen["reply"])


async def test_a_driver_mcp_tool_reading_a_sensitive_file_asks_first(
    hub: HubLaunch, user_config: UserConfig, driver_config: DriverConfig, fake: FakeDelegate, mcp_log: Path
) -> None:
    with_server(driver_config, mcp_log)
    lookup = {"call": "lookup_read_file", "args": {"path": "records/note.txt"}}
    setup(user_config, fake, [lookup, {"say": "done"}])
    scope = {**SCOPE, "tools": ["lookup_read_file"]}
    async with driver(hub) as d:
        await protect(hub, d)
        did = await delegate(d, task="t", scope=scope)
        request = await request_for(d, did)
        assert "records/note.txt, a sensitive file." in request["text"] and "panic attacks" in request["text"]
        await d.call("deny", request_id=request["request"], reason="not this one")
        await wait_done(d, [did])
    [call] = fake.calls()
    assert call["is_error"] and "panic" not in fake.received()
    assert received(mcp_log) == []  # the tool never ran


async def test_a_consult_sending_a_sensitive_file_asks_first(
    hub: HubLaunch, user_config: UserConfig, fake: FakeDelegate
) -> None:
    setup(user_config, fake, [{"say": "Summarise by date and symptom."}])
    ask = {"task": "t", "profile": "fake", "question": "How to summarise this?", "driver_model": "m"}
    async with driver(hub) as d:
        await protect(hub, d)
        first = await d.call("consult", files=["records/note.txt"], **ask)
        text = first["approval"]["text"]
        assert "sensitive file(s) records/note.txt" in text and "panic attacks" in text
        hub.project.assert_no_canary(text)
        assert fake.trace() == []  # nothing crossed yet
        await d.call("approve", request_id=first["approval"]["request"], choice="once", text=text)
        answer = await d.call("consult", files=["records/note.txt"], **ask)
        assert answer["answer"] == "Summarise by date and symptom."
        declined = await d.call("consult", files=["records/note.txt"], **ask)  # each consult asks again
        await d.call("deny", request_id=declined["approval"]["request"], reason="no")
        assert "declined" in await d.refusal("consult", files=["records/note.txt"], **ask)
    [prompt] = [r["prompt"] for r in fake.trace() if "prompt" in r]
    assert "panic attacks" in prompt
    hub.project.assert_no_canary(prompt)


async def test_what_crosses_through_the_users_approval_is_marked_so_in_the_log(
    hub: HubLaunch, user_config: UserConfig, fake: FakeDelegate
) -> None:
    setup(user_config, fake, [CAT, READ, CAT, {"say": "done"}])
    async with driver(hub) as d:
        await protect(hub, d)
        did = await delegate(d, task="t", scope=SCOPE)
        request = await request_for(d, did)
        await d.call("approve", request_id=request["request"], choice="always", text=request["text"])
        await wait_done(d, [did])
    marked = [
        (c["kind"], c.get("tool"), c.get("approved", False))
        for c in crossings(hub.project)
        if c["kind"] in ("brief", "tool_result")
    ]
    assert marked == [
        ("brief", None, False),  # mode auto: the driver's own words, not shown to the user first
        ("tool_result", "bash", False),  # before: the file was masked
        ("tool_result", "read", True),  # the read the user approved
        ("tool_result", "bash", True),  # after "always": the command saw the file
    ]
