"""Ticket 15: budgets and usage limits (R4.4, R4.5)."""

from __future__ import annotations

from typing import Any

import pytest
from harness import TWO_PROFILES, Driver, FakeDelegate, HubLaunch, UserConfig, driver
from test_delegation import AUTO, delegate

PRICED = "price_in = 10\nprice_out = 20"  # USD per million tokens
TURN: list[dict[str, Any]] = [
    {"tokens": {"inputTokens": 20000, "outputTokens": 10000, "totalTokens": 30000}},
    {"say": "done"},
]
COST = 0.4  # 20k x $10/M + 10k x $20/M


def setup(user_config: UserConfig, fake: FakeDelegate, budgets: str, pricing: str = PRICED) -> None:
    fake.script(TURN)
    user_config.write(TWO_PROFILES + fake.profile(pricing=pricing) + AUTO + budgets)


async def events_until(d: Driver, did: str, kinds: set[str]) -> list[dict[str, Any]]:
    seen: list[dict[str, Any]] = []
    for _ in range(30):
        seen += (await d.call("wait", ids=[did], timeout=1))["events"]
        if any(e["type"] in kinds for e in seen):
            return seen
    raise AssertionError(f"no {kinds}: {seen}")


async def test_profiles_shows_the_budget_left_after_spending(
    hub: HubLaunch, user_config: UserConfig, fake: FakeDelegate
) -> None:
    setup(user_config, fake, "\n[budgets.profiles.fake]\nusd = 1\n")
    async with driver(hub) as d:
        did = await delegate(d)
        [done] = await events_until(d, did, {"done"})
        assert done["cost"] == {"usd": COST, "turns": 1}
        [profile] = [p for p in (await d.call("profiles"))["profiles"] if p["id"] == "fake"]
    assert profile["budget_left"] == {"usd": 0.6}


async def test_reaching_a_budget_pauses_the_next_delegation_with_a_request(
    hub: HubLaunch, user_config: UserConfig, fake: FakeDelegate
) -> None:
    setup(user_config, fake, "\n[budgets.profiles.fake]\nusd = 0.5\n")
    async with driver(hub) as d:
        await events_until(d, await delegate(d), {"done"})  # spends 0.4 of 0.5
        await events_until(d, await delegate(d), {"done"})  # 0.1 left: still starts, spends 0.4 more
        third = await delegate(d)
        [request] = await events_until(d, third, {"request"})
        assert request["text"].startswith(
            f"Delegation {third} (task invoices, profile fake) has reached a budget:"
        )
        assert "profile fake today: spent $0.80 of $0.50" in request["text"]
        await d.call("deny", request_id=request["request"], reason="enough for today")
        [failed] = await events_until(d, third, {"failed"})
        assert "budget" in failed["reason"]
        fourth = await delegate(d)
        [again] = await events_until(d, fourth, {"request"})
        await d.call("approve", request_id=again["request"], choice="once", text=again["text"])
        await events_until(d, fourth, {"done"})
    assert sum(1 for r in fake.trace() if "prompt" in r) == 3  # the denied one never started


async def test_a_task_budget_covers_only_its_task(
    hub: HubLaunch, user_config: UserConfig, fake: FakeDelegate
) -> None:
    setup(user_config, fake, "\n[budgets.task]\nusd = 0.3\n")
    async with driver(hub) as d:
        await events_until(d, await delegate(d), {"done"})
        held = await delegate(d)
        [request] = await events_until(d, held, {"request"})
        assert "task invoices: spent $0.40 of $0.30" in request["text"]
        await d.call("deny", request_id=request["request"], reason="no")
        await events_until(d, await delegate(d, task="another task"), {"done"})


async def test_a_subscription_counts_turns(
    hub: HubLaunch, user_config: UserConfig, fake: FakeDelegate
) -> None:
    setup(
        user_config,
        fake,
        "\n[budgets.profiles.fake]\nturns = 1\nseconds = 600\n",
        pricing="subscription = true",
    )
    async with driver(hub) as d:
        [done] = await events_until(d, await delegate(d), {"done"})
        assert done["cost"]["turns"] == 1 and "usd" not in done["cost"]
        [request] = await events_until(d, await delegate(d), {"request"})
        assert "profile fake today: 1 of 1 turns" in request["text"]


async def test_a_usage_limit_is_reported_once_with_its_reset_time_and_not_retried(
    hub: HubLaunch, user_config: UserConfig, fake: FakeDelegate
) -> None:
    fake.script([{"fail": "Claude AI usage limit reached. Your limit resets at 5am (Europe/London)."}])
    user_config.write(TWO_PROFILES + fake.profile() + AUTO)
    async with driver(hub) as d:
        did = await delegate(d)
        events = await events_until(d, did, {"usage_limit", "failed", "done"})
        assert [e["type"] for e in events] == ["usage_limit"]
        assert events[0]["resets"] == "5am (Europe/London)"
        assert events[0]["profile"] == "fake"
        assert (await d.call("wait", ids=[did], timeout=2))["events"] == []
    assert sum(1 for r in fake.trace() if "prompt" in r) == 1


@pytest.mark.parametrize(
    "message",
    [
        "Workspace usage limit reached. Model use is paused until the limit resets.",  # OpenCode 2.4.2
        "insufficient_quota: You exceeded your current quota.",  # an OpenAI-compatible provider
    ],
)
async def test_a_usage_limit_without_a_reset_time_is_still_one(
    hub: HubLaunch, user_config: UserConfig, fake: FakeDelegate, message: str
) -> None:
    fake.script([{"fail": message}])
    user_config.write(TWO_PROFILES + fake.profile() + AUTO)
    async with driver(hub) as d:
        events = await events_until(d, await delegate(d), {"usage_limit", "failed", "done"})
    assert [(e["type"], e.get("resets")) for e in events] == [("usage_limit", "unknown")]


async def test_a_turn_approved_past_a_time_budget_is_not_cut_short(
    hub: HubLaunch, user_config: UserConfig, fake: FakeDelegate
) -> None:
    fake.script([{"sleep": 2}, {"say": "done"}])
    user_config.write(
        TWO_PROFILES
        + fake.profile(pricing="subscription = true")
        + AUTO
        + "\n[budgets.profiles.fake]\nseconds = 1\n"
    )
    async with driver(hub) as d:
        [first] = await events_until(d, await delegate(d), {"done"})
        assert first["stop"] == "timeout"  # the time budget capped it
        second = await delegate(d)
        [request] = await events_until(d, second, {"request"})
        await d.call("approve", request_id=request["request"], choice="once", text=request["text"])
        events = await events_until(d, second, {"done"})
    assert events[-1]["stop"] == "end_turn" and events[-1]["summary"] == "done"


async def test_an_ordinary_failure_is_not_taken_for_a_usage_limit(
    hub: HubLaunch, user_config: UserConfig, fake: FakeDelegate
) -> None:
    fake.script([{"fail": "Disk quota exceeded; the rate limit was hit too, connection reset by peer."}])
    user_config.write(TWO_PROFILES + fake.profile() + AUTO)
    async with driver(hub) as d:
        events = await events_until(d, await delegate(d), {"usage_limit", "failed"})
    assert [e["type"] for e in events] == ["failed"]
