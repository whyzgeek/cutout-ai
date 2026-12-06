"""Ticket 14: the task ledger, `disclosed`, and independence groups (R2.12, R2.13)."""

from __future__ import annotations

from typing import Any

from harness import TWO_PROFILES, FakeDelegate, HubLaunch, UserConfig, driver
from test_delegation import AUTO, delegate, wait_done

ALL_DETECTORS = '\n[project]\nmode = "auto"\n'


def read(path: str) -> dict[str, Any]:
    return {"call": "read", "args": {"filePath": path}}


async def test_disclosed_reflects_everything_the_task_sent(
    hub: HubLaunch, user_config: UserConfig, fake: FakeDelegate
) -> None:
    (hub.project.root / "notes.txt").write_text("Call Sofia Martinez about the invoices.\n")
    fake.script([read("data/customers.csv"), read("config/settings.toml"), read("notes.txt")])
    user_config.write(TWO_PROFILES + fake.profile() + ALL_DETECTORS + '\n[rules]\nnormal = ["notes.txt"]\n')
    async with driver(hub) as d:
        assert await d.call("disclosed", task="invoices") == {
            "task": "invoices",
            "crossings": 0,
            "providers": [],
            "stand_ins": {},
            "stand_in_values": {},
            "real_values": {},
        }
        await wait_done(d, [await delegate(d, scope={"write": ["."]})], sensitive="once")
        disclosed = await d.call("disclosed", task="invoices")
    assert disclosed["providers"] == ["fake-cloud"]
    assert disclosed["crossings"] >= 4  # the brief and three reads
    assert disclosed["stand_ins"]["PERSON"] == 2 and disclosed["stand_ins"]["SECRET"] == 2
    assert disclosed["stand_ins"]["EMAIL_ADDRESS"] == 2 and disclosed["stand_ins"]["IBAN_CODE"] == 2
    assert disclosed["real_values"] == {"PERSON": 1}  # the name in the file the user lowered to normal
    hub.project.assert_no_canary(str(disclosed))


async def test_the_ledger_survives_a_restart_and_keeps_tasks_apart(
    hub: HubLaunch, user_config: UserConfig, fake: FakeDelegate
) -> None:
    fake.script([read("config/settings.toml")])
    user_config.write(TWO_PROFILES + fake.profile() + AUTO)
    async with driver(hub) as d:
        await wait_done(d, [await delegate(d, scope={"write": ["config/"]})], sensitive="once")
        before = await d.call("disclosed", task="invoices")
    async with driver(hub) as d:
        assert await d.call("disclosed", task="invoices") == before
        assert (await d.call("disclosed", task="another"))["crossings"] == 0
    assert before["stand_ins"] == {"SECRET": 2}


async def test_an_independence_group_refuses_a_shared_provider(
    hub: HubLaunch, user_config: UserConfig, fake: FakeDelegate
) -> None:
    fake.script([])
    profiles = (
        fake.profile("alpha", ("cloud-a", "router-x"))
        + fake.profile("beta", ("cloud-b", "router-x"))
        + fake.profile("gamma", ("cloud-c",))
    )
    user_config.write(TWO_PROFILES + profiles + AUTO)
    async with driver(hub) as d:
        first = await delegate(d, profile="alpha", group="split-1", scope={"write": ["src/"]})
        args = {"task": "invoices", "brief": "b", "driver_model": "m", "group": "split-1"}
        error = await d.refusal("delegate", profile="beta", scope={"write": ["tests/"]}, **args)
        assert "group split-1" in error and "router-x" in error and first in error
        other = await delegate(d, profile="gamma", group="split-1", scope={"write": ["tests/"]})
        await delegate(d, profile="beta", scope={"write": ["notes/"]})  # outside the group: fine
        await wait_done(d, [first, other])


async def test_groups_belong_to_a_task_and_survive_a_restart(
    hub: HubLaunch, user_config: UserConfig, fake: FakeDelegate
) -> None:
    fake.script([])
    user_config.write(
        TWO_PROFILES + fake.profile("alpha", ("cloud-a",)) + fake.profile("beta", ("cloud-a",)) + AUTO
    )
    async with driver(hub) as d:
        first = await delegate(d, profile="alpha", group="g", scope={"write": ["src/"]})
        await wait_done(d, [first])
        other_task = await delegate(d, profile="beta", group="g", task="another", scope={"write": ["src/"]})
        await wait_done(d, [other_task])  # the same group name in another task is another group
    async with driver(hub) as d:
        await d.review_map()
        args = {
            "task": "invoices",
            "brief": "b",
            "driver_model": "m",
            "group": "g",
            "scope": {"write": ["tests/"]},
        }
        assert "cloud-a" in await d.refusal(
            "delegate", profile="beta", **args
        )  # remembered across the restart
