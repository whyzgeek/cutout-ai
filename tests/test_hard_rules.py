"""Ticket 04: hard rules and the permission ceiling (check-sequence steps 2 and 3; R3.1, R3.2, R3.5)."""

from __future__ import annotations

import copy
from typing import Any

import pytest
from harness import (
    LOCAL_DRIVER_CONFIG,
    TWO_PROFILES,
    DriverConfig,
    FakeDelegate,
    HubLaunch,
    UserConfig,
    crossings,
    driver,
)
from test_delegation import AUTO, delegate, wait_done

EVERYTHING = {"write": ["."]}


def run(user_config: UserConfig, fake: FakeDelegate, calls: list[dict[str, Any]], extra: str = "") -> None:
    fake.script(calls)
    user_config.write(TWO_PROFILES + fake.profile() + AUTO + extra)


def read(path: str) -> dict[str, Any]:
    return {"call": "read", "args": {"filePath": path}}


def write(path: str, content: str = "changed") -> dict[str, Any]:
    return {"call": "write", "args": {"filePath": path, "content": content}}


async def test_secret_paths_are_refused_with_the_rule_to_add_and_nothing_crosses(
    hub: HubLaunch, user_config: UserConfig, fake: FakeDelegate
) -> None:
    run(user_config, fake, [read(".env"), write(".env"), read("src/billing/../../.env")])
    before = (hub.project.root / ".env").read_text()
    async with driver(hub) as d:
        await wait_done(d, [await delegate(d, scope=EVERYTHING)])
        assert (await d.call("wait", ids=[], timeout=0))["events"] == []  # no request: nothing to approve
    replies = [c["reply"] for c in fake.calls()]
    assert all(c["is_error"] for c in fake.calls())
    assert all(".env is secret (secret path rule .env)" in r for r in replies), replies
    assert all('[rules]\nnormal = [".env"]\nsensitive = [".env"]' in r for r in replies), replies
    assert (hub.project.root / ".env").read_text() == before
    hub.project.assert_no_canary(fake.received())
    hub.project.assert_no_canary("\n".join(r["text"] for r in crossings(hub.project)))


async def test_a_config_secret_rule_says_which_rule_to_remove(
    hub: HubLaunch, user_config: UserConfig, fake: FakeDelegate
) -> None:
    run(user_config, fake, [read("src/billing/invoice.py")], '\n[rules]\nsecret = ["src/billing/"]\n')
    async with driver(hub) as d:
        await wait_done(d, [await delegate(d, scope=EVERYTHING)])
    [call] = fake.calls()
    assert 'remove "src/billing/" from [rules] secret' in call["reply"], call


async def test_a_class_the_driver_model_raised_is_enforced(
    hub: HubLaunch, user_config: UserConfig, fake: FakeDelegate
) -> None:
    run(user_config, fake, [read("README.md")])
    async with driver(hub) as d:
        await d.call("classify", paths=["README.md"], to="secret")
        await wait_done(d, [await delegate(d, scope=EVERYTHING)])
    [call] = fake.calls()
    assert call["is_error"] and "README.md is secret (raised by the driver model)" in call["reply"]


async def test_cutout_own_files_are_refused_with_no_rule_to_add(
    hub: HubLaunch, user_config: UserConfig, fake: FakeDelegate
) -> None:
    hub.project.write_config("")
    run(user_config, fake, [read("cutout.toml"), write(".cutout/rules.json", "{}")])
    async with driver(hub) as d:
        await wait_done(d, [await delegate(d, scope=EVERYTHING)])
    assert all("Cutout's own config or state; no rule allows it" in c["reply"] for c in fake.calls())


def deny_config(**changes: Any) -> dict[str, Any]:
    config = copy.deepcopy(LOCAL_DRIVER_CONFIG)
    config.update(changes)
    return config


@pytest.mark.parametrize(
    ("config", "calls", "refused"),
    [
        (
            deny_config(permissions=[{"action": "read", "resource": "tests/*", "effect": "deny"}]),
            [read("tests/test_invoice.py"), read("README.md")],
            [True, False],
        ),
        (
            deny_config(permission={"edit": {"src/billing/*": "deny"}}),
            [write("src/billing/tax.py"), write("README.md", "# Billing\n")],
            [True, False],
        ),
        (
            deny_config(
                permissions=[
                    {"action": "edit", "resource": "*", "effect": "deny"},
                    {"action": "edit", "resource": "src/*", "effect": "allow"},
                ]
            ),
            [write("src/billing/tax.py"), write("README.md")],
            [False, True],
        ),
        (
            deny_config(permission="deny"),
            [read("README.md")],
            [True],
        ),
    ],
)
async def test_what_the_driver_harness_denies_is_refused_with_a_reason(
    hub: HubLaunch,
    user_config: UserConfig,
    driver_config: DriverConfig,
    fake: FakeDelegate,
    config: dict[str, Any],
    calls: list[dict[str, Any]],
    refused: list[bool],
) -> None:
    driver_config.write(config)
    run(user_config, fake, calls)
    async with driver(hub) as d:
        await wait_done(d, [await delegate(d, scope=EVERYTHING)])
    assert [c["is_error"] for c in fake.calls()] == refused
    for c, no in zip(fake.calls(), refused, strict=True):
        if no:
            assert "the driver harness's own permissions deny" in c["reply"], c


async def test_every_refusal_is_logged(hub: HubLaunch, user_config: UserConfig, fake: FakeDelegate) -> None:
    run(user_config, fake, [read(".env"), read("data/customers.csv"), read("cutout.toml")])
    hub.project.write_config("")
    async with driver(hub) as d:
        await wait_done(d, [await delegate(d, scope={"write": ["src/"], "read": [".env", "cutout.toml"]})])
    refusals = [r for r in crossings(hub.project) if r["kind"] == "refusal"]
    assert [(r["tool"], r["path"]) for r in refusals] == [
        ("read", ".env"),
        ("read", "data/customers.csv"),
        ("read", "cutout.toml"),
    ]
    assert [r["rule"] for r in refusals] == ["hard rule: secret", "user", "hard rule: Cutout's own files"]
