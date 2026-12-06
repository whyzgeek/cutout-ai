"""Ticket 03: the first delegation end to end, with the scripted fake delegate as a local process over ACP."""

from __future__ import annotations

import asyncio
import time
from pathlib import Path
from typing import Any

import pytest
from harness import TWO_PROFILES, Driver, FakeDelegate, HubLaunch, UserConfig, crossings, driver

AUTO = '\n[project]\nmode = "auto"\n\n[detectors]\nuse = ["detect-secrets"]\n'
SCOPE = {"write": ["src/billing/"], "read": ["README.md", "tests/"]}


def setup(
    user_config: UserConfig, fake: FakeDelegate, *turns: list[dict[str, Any]], mode: str = AUTO
) -> None:
    """The fake delegate's turns, and a user config with its profile (`mode`: the config's tail)."""
    fake.script(*turns)
    user_config.write(TWO_PROFILES + fake.profile() + mode)


async def delegate(d: Driver, brief: str = "Add a tax line to invoices.", **kw: Any) -> str:
    if not d.map_reviewed:
        await d.review_map()
    args = {"task": "invoices", "profile": "fake", "brief": brief, "scope": SCOPE, "driver_model": "local-x"}
    result = await d.call("delegate", **{**args, **kw})
    return str(result["id"])


async def wait_done(
    d: Driver, ids: list[str], timeout: float = 20, sensitive: str | None = None
) -> list[dict[str, Any]]:
    """Call `wait` until every id has a done (or failed) event; deny any request on the way (the user says
    no), except reads of sensitive files when `sensitive` is the user's answer to those ("once"/"always").
    Returns the done and failed events."""
    events: list[dict[str, Any]] = []
    for _ in range(20):
        for event in (await d.call("wait", ids=ids, timeout=timeout))["events"]:
            if event["type"] == "request" and sensitive and ", a sensitive file." in event["text"]:
                await d.call("approve", request_id=event["request"], choice=sensitive, text=event["text"])
            elif event["type"] == "request":
                await d.call("deny", request_id=event["request"], reason="not for this part")
            else:
                events.append(event)
        if {e["id"] for e in events if e["type"] in ("done", "failed")} >= set(ids):
            return events
    raise AssertionError(f"not done: {events}")


async def test_a_delegation_runs_and_reports_done_with_a_summary(
    hub: HubLaunch, user_config: UserConfig, fake: FakeDelegate
) -> None:
    setup(user_config, fake, [{"say": "Added the tax line."}])
    async with driver(hub) as d:
        did = await delegate(d)
        events = await wait_done(d, [did])
    assert events == [
        {
            "id": did,
            "type": "done",
            "stop": "end_turn",
            "summary": "Added the tax line.",
            "wrote": [],
            "cost": {"usd": 0.0, "turns": 1},
        }
    ]
    [prompt] = [r["prompt"] for r in fake.trace() if "prompt" in r]
    assert prompt.endswith("Add a tax line to invoices.")


async def test_the_delegate_is_told_its_scope_first(
    hub: HubLaunch, user_config: UserConfig, fake: FakeDelegate
) -> None:
    setup(user_config, fake, [])
    async with driver(hub) as d:
        await wait_done(d, [await delegate(d)])
    [prompt] = [r["prompt"] for r in fake.trace() if "prompt" in r]
    preamble, brief = prompt.split("\n\n")
    assert "You may read and write: src/billing/" in preamble
    assert "You may also read: README.md, tests/" in preamble
    assert brief == "Add a tax line to invoices."


async def test_reads_and_writes_inside_the_scope_work_and_land_on_disk(
    hub: HubLaunch, user_config: UserConfig, fake: FakeDelegate
) -> None:
    setup(
        user_config,
        fake,
        [
            {"call": "read", "args": {"filePath": "src/billing/invoice.py"}},
            {"call": "read", "args": {"filePath": "README.md"}},
            {"call": "write", "args": {"filePath": "src/billing/tax.py", "content": "RATE = 0.2\n"}},
            {"say": "Done."},
        ],
    )
    async with driver(hub) as d:
        did = await delegate(d)
        [event] = await wait_done(d, [did])
    root = hub.project.root
    assert (root / "src/billing/tax.py").read_text() == "RATE = 0.2\n"
    assert event["wrote"] == ["src/billing/tax.py"]
    replies = [(c["reply"], c["is_error"]) for c in fake.calls()]
    assert replies == [
        ((root / "src/billing/invoice.py").read_text(), False),
        ("# Billing service\n\nSends monthly invoices to customers.\n", False),
        ("wrote src/billing/tax.py", False),
    ]


async def test_anything_outside_the_scope_is_refused_and_no_canary_crosses(
    hub: HubLaunch, user_config: UserConfig, fake: FakeDelegate
) -> None:
    root = hub.project.root
    (root / "src/billing/link.txt").symlink_to(root / ".env")
    outside = root.parent / "outside.txt"
    outside.write_text("not part of the project\n")
    calls = [
        {"call": "read", "args": {"filePath": ".env"}},
        {"call": "read", "args": {"filePath": "data/customers.csv"}},
        {"call": "read", "args": {"filePath": "src/billing/link.txt"}},
        {"call": "read", "args": {"filePath": "../outside.txt"}},
        {"call": "read", "args": {"filePath": str(root / "config/settings.toml")}},
        {"call": "write", "args": {"filePath": "README.md", "content": "changed"}},
        {"call": "write", "args": {"filePath": "src/billing/../../.env", "content": "X=1"}},
    ]
    setup(user_config, fake, calls)
    before = {p: p.read_bytes() for p in root.rglob("*") if p.is_file()}
    async with driver(hub) as d:
        [event] = await wait_done(d, [await delegate(d)])
    assert [c["is_error"] for c in fake.calls()] == [True] * len(calls)
    assert all("refused" in c["reply"] for c in fake.calls())
    assert event["wrote"] == []
    assert {p: p.read_bytes() for p in root.rglob("*") if p.is_file() and ".cutout" not in p.parts} == before
    hub.project.assert_no_canary(fake.received())
    hub.project.assert_no_canary("\n".join(r["text"] for r in crossings(hub.project)))


async def test_the_proxied_tools_refuse_calls_without_the_delegation_token(
    hub: HubLaunch, user_config: UserConfig, fake: FakeDelegate
) -> None:
    read = {"call": "read", "args": {"filePath": "README.md"}}
    setup(user_config, fake, [{**read, "token": ""}, {**read, "token": "guessed"}, read])
    async with driver(hub) as d:
        await wait_done(d, [await delegate(d)])
    assert [c["status"] for c in fake.calls()] == [401, 401, 200]
    assert [c["reply"] for c in fake.calls()][:2] == ["unauthorized", "unauthorized"]


async def test_every_crossing_is_logged(hub: HubLaunch, user_config: UserConfig, fake: FakeDelegate) -> None:
    setup(
        user_config,
        fake,
        [{"call": "read", "args": {"filePath": "README.md"}}, {"call": "read", "args": {"filePath": ".env"}}],
    )
    async with driver(hub) as d:
        did = await delegate(d)
        await wait_done(d, [did])
    log = crossings(hub.project)
    common = {
        "delegation": did,
        "task": "invoices",
        "profile": "fake",
        "providers": ["fake-cloud"],
        "driver_model": "local-x",
    }
    assert [{k: r[k] for k in common} for r in log] == [common] * 3
    assert [(r["kind"], r.get("tool")) for r in log] == [
        ("brief", None),
        ("tool_result", "read"),
        ("refusal", "read"),
    ]
    assert log[0]["text"] == next(r["prompt"] for r in fake.trace() if "prompt" in r)
    assert log[1]["text"].startswith("# Billing service") and log[2]["text"].startswith(
        "refused: .env is secret"
    )
    assert all(r["t"].endswith("+00:00") for r in log)


async def test_wait_batches_events_from_several_delegations(
    hub: HubLaunch, user_config: UserConfig, fake: FakeDelegate
) -> None:
    setup(user_config, fake, [{"say": "ok"}])
    async with driver(hub) as d:
        first, second = await delegate(d), await delegate(d)
        await asyncio.sleep(3)  # both finish meanwhile
        result = await d.call("wait", ids=[first, second], timeout=5)
    assert sorted(e["id"] for e in result["events"]) == [first, second]
    assert result["running"] == []


async def test_delegate_returns_at_once_and_wait_returns_at_its_timeout(
    hub: HubLaunch, user_config: UserConfig, fake: FakeDelegate
) -> None:
    setup(user_config, fake, [{"sleep": 30}])
    async with driver(hub) as d:
        t0 = time.monotonic()
        did = await delegate(d)
        assert time.monotonic() - t0 < 5
        result = await d.call("wait", ids=[did], timeout=1)
        assert result == {"events": [], "running": [did]}
        assert time.monotonic() - t0 < 10


async def test_wait_for_one_delegation_leaves_the_others_events(
    hub: HubLaunch, user_config: UserConfig, fake: FakeDelegate
) -> None:
    setup(user_config, fake, [{"say": "ok"}])
    async with driver(hub) as d:
        first, second = await delegate(d), await delegate(d)
        await wait_done(d, [first])
        assert [e["id"] for e in await wait_done(d, [second])] == [second]


async def test_the_delegate_gets_its_credential_variable_and_nothing_else(
    hub: HubLaunch, user_config: UserConfig, fake: FakeDelegate
) -> None:
    hub.env.update(FAKE_DELEGATE_KEY="key-for-the-delegate", OTHER_SECRET="AKIAZ7CUTOUTCANARY01")
    setup(user_config, fake, [])
    async with driver(hub) as d:
        await wait_done(d, [await delegate(d)])
    [start] = [r for r in fake.trace() if "servers" in r]
    assert start["servers"] == ["cutout"]
    assert start["env"]["FAKE_DELEGATE_KEY"] == "key-for-the-delegate"
    assert "OTHER_SECRET" not in start["env"] and "XDG_CONFIG_HOME" not in start["env"]
    assert not Path(start["cwd"]).resolve().is_relative_to(hub.project.root.resolve())


@pytest.mark.parametrize(
    ("project_config", "args", "expected"),
    [
        ('mode = "local-only"\n', {}, "local-only"),
        ("", {"profile": "frontier"}, "profile 'frontier' isn't allowed here; allowed: ['fake']"),
        ("", {"scope": {"write": ["../elsewhere"]}}, "scope path '../elsewhere' is outside the project"),
        ("", {"scope": {"write": ["src"], "secrets": ["all"]}}, "secrets"),
    ],
)
async def test_delegate_refuses_with_a_reason(
    hub: HubLaunch,
    user_config: UserConfig,
    fake: FakeDelegate,
    project_config: str,
    args: dict[str, Any],
    expected: str,
) -> None:
    setup(user_config, fake, [])
    hub.project.write_config('[project]\nprofiles = ["fake"]\n' + project_config)
    async with driver(hub) as d:
        base = {"task": "t", "profile": "fake", "brief": "b", "scope": SCOPE, "driver_model": "m"}
        assert expected in await d.refusal("delegate", **{**base, **args})
    assert fake.trace() == []


async def test_cutout_own_config_and_state_are_never_served_whatever_the_scope(
    hub: HubLaunch, user_config: UserConfig, fake: FakeDelegate
) -> None:
    hub.project.write_config('[project]\nprofiles = ["fake"]\n')
    calls = [
        {"call": "read", "args": {"filePath": "cutout.toml"}},
        {"call": "write", "args": {"filePath": "cutout.toml", "content": "[project]\n"}},
        {"call": "read", "args": {"filePath": ".cutout/log/crossings.jsonl"}},
        {"call": "write", "args": {"filePath": ".cutout/map.json", "content": "{}"}},
    ]
    setup(user_config, fake, calls)
    async with driver(hub) as d:
        await wait_done(d, [await delegate(d, scope={"write": ["."]})])
    assert [c["is_error"] for c in fake.calls()] == [True] * 4
    assert all("Cutout's own config or state" in c["reply"] for c in fake.calls())
    assert (hub.project.root / "cutout.toml").read_text() == '[project]\nprofiles = ["fake"]\n'
    assert (hub.project.root / ".cutout/map.json").read_text() != "{}"


async def test_wait_returns_at_once_when_nothing_is_running(
    hub: HubLaunch, user_config: UserConfig, fake: FakeDelegate
) -> None:
    setup(user_config, fake, [])
    async with driver(hub) as d:
        t0 = time.monotonic()
        assert await d.call("wait", ids=[], timeout=60) == {"events": [], "running": []}
        assert await d.call("wait", ids=["d9"], timeout=60) == {"events": [], "running": []}
        assert time.monotonic() - t0 < 10
