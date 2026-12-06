"""M3 ticket 05: mode `ask` (R2.7): the user approves each delegation and consult, seeing what would cross."""

from __future__ import annotations

import asyncio
from typing import Any

from harness import FakeDelegate, HubLaunch, UserConfig, crossings, driver
from test_budgets import events_until
from test_delegation import delegate
from test_delegation import setup as shared_setup

ASK = '\n[project]\nmode = "ask"\n\n[detectors]\nuse = ["detect-secrets"]\n'
BRIEF = "Rotate the key AKIAZ7CUTOUTCANARY01 in src/billing."


def setup(user_config: UserConfig, fake: FakeDelegate, *turns: list[dict[str, Any]]) -> None:
    shared_setup(user_config, fake, *turns, mode=ASK)


async def test_a_delegation_starts_only_after_the_users_once(
    hub: HubLaunch, user_config: UserConfig, fake: FakeDelegate
) -> None:
    setup(user_config, fake, [{"say": "done"}])
    async with driver(hub) as d:
        did = await delegate(d, brief=BRIEF, scope={"write": ["src/billing/"]})
        [request] = [e for e in await events_until(d, did, {"request"}) if e["type"] == "request"]
        assert fake.trace() == []  # nothing has started
        assert "fake-cloud" in request["text"] and "src/billing" in request["text"]
        assert "CUTOUT_SECRET" in request["text"]  # the brief as it would cross: with stand-ins
        hub.project.assert_no_canary(request["text"])
        await d.call("approve", request_id=request["request"], choice="once", text=request["text"])
        events = await events_until(d, did, {"done", "failed"})
    assert events[-1]["type"] == "done"
    hub.project.assert_no_canary(fake.received())
    [brief] = [c for c in crossings(hub.project) if c["kind"] == "brief"]
    assert brief["approved"] is True  # the user saw it as it would cross


async def test_a_denied_delegation_never_starts(
    hub: HubLaunch, user_config: UserConfig, fake: FakeDelegate
) -> None:
    setup(user_config, fake, [{"say": "done"}])
    async with driver(hub) as d:
        did = await delegate(d, brief=BRIEF, scope={"write": ["src/billing/"]})
        [request] = [e for e in await events_until(d, did, {"request"}) if e["type"] == "request"]
        await d.call("deny", request_id=request["request"], reason="not this one")
        events = await events_until(d, did, {"done", "failed"})
    assert events[-1]["type"] == "failed" and "not this one" in events[-1]["reason"]
    assert fake.trace() == []


async def test_a_consult_runs_once_per_approval(
    hub: HubLaunch, user_config: UserConfig, fake: FakeDelegate
) -> None:
    setup(user_config, fake, [{"say": "Use a lookup table."}])
    question = {"task": "t", "profile": "fake", "question": "How to map tax codes?", "driver_model": "m"}
    async with driver(hub) as d:
        await d.review_map()
        first = await d.call("consult", **question)
        assert "approval" in first and fake.trace() == []
        await d.call(
            "approve", request_id=first["approval"]["request"], choice="once", text=first["approval"]["text"]
        )
        answer = await d.call("consult", **question)
        assert answer["answer"] == "Use a lookup table."
        again = await d.call("consult", **question)
        assert "approval" in again  # an approval is used once


async def test_a_reply_crosses_only_after_the_users_once(
    hub: HubLaunch, user_config: UserConfig, fake: FakeDelegate
) -> None:
    """A reply can carry a whole follow-up task: in mode `ask` the user approves it too."""
    setup(user_config, fake, [{"say": "Which rate?"}], [{"say": "Done."}])

    async def answer(did: str, choice: str) -> dict[str, Any]:
        [request] = [e for e in await events_until(d, did, {"request"}) if e["type"] == "request"]
        if choice == "deny":
            await d.call("deny", request_id=request["request"], reason="not that")
        else:
            await d.call("approve", request_id=request["request"], choice="once", text=request["text"])
        return request

    async with driver(hub) as d:
        did = await delegate(d, brief="Add a tax line.", scope={"write": ["src/billing/"]})
        await answer(did, "once")
        await events_until(d, did, {"done"})
        await d.call("reply", id=did, text="Use AKIAZ7CUTOUTCANARY01 and 20 percent.", driver_model="m")
        request = await answer(did, "deny")
        assert "Reply to delegate" in request["text"] and "CUTOUT_SECRET" in request["text"]
        declined = await events_until(d, did, {"reply_declined"})
        assert "not that" in declined[-1]["reason"]
        await d.call("reply", id=did, text="Use 20 percent.", driver_model="m")
        await answer(did, "once")
        events = await events_until(d, did, {"done"})
    assert events[-1]["summary"] == "Done."
    prompts = [r["prompt"] for r in fake.trace() if "prompt" in r]
    assert prompts[1] == "Use 20 percent." and len(prompts) == 2  # the declined reply never crossed
    hub.project.assert_no_canary(fake.received())


async def test_an_unanswered_consult_request_lapses(
    hub: HubLaunch, user_config: UserConfig, fake: FakeDelegate
) -> None:
    shared_setup(user_config, fake, [{"say": "ok"}], mode=ASK + "\n[delegates]\nhold_timeout = 1\n")
    question = {"task": "t", "profile": "fake", "question": "How to map tax codes?", "driver_model": "m"}
    async with driver(hub) as d:
        await d.review_map()
        first = (await d.call("consult", **question))["approval"]
        await asyncio.sleep(1.5)
        second = (await d.call("consult", **question))["approval"]
        assert second["request"] != first["request"]  # the old one lapsed: a fresh request
        error = await d.refusal("approve", request_id=first["request"], choice="once", text=first["text"])
        assert "no pending request" in error
