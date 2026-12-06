"""M3 ticket 04: `reply`: answering a delegate, and follow-ups in the same session (R6.4)."""

from __future__ import annotations

from harness import FakeDelegate, HubLaunch, UserConfig, crossings, driver
from test_delegation import delegate, setup, wait_done

SCOPE = {"write": ["src/billing/"]}


async def test_a_reply_starts_a_new_turn_in_the_same_session(
    hub: HubLaunch, user_config: UserConfig, fake: FakeDelegate
) -> None:
    write = {"call": "write", "args": {"filePath": "src/billing/rate.py", "content": "RATE = 0.2\n"}}
    setup(user_config, fake, [{"say": "Which tax rate should I use?"}], [write, {"say": "Done."}])
    async with driver(hub) as d:
        did = await delegate(d, scope=SCOPE)
        [asked] = await wait_done(d, [did])
        assert asked["type"] == "done" and asked["summary"] == "Which tax rate should I use?"
        assert (await d.call("reply", id=did, text="Use 20 percent.", driver_model="m"))["id"] == did
        [done] = await wait_done(d, [did])
    assert done["type"] == "done" and done["summary"] == "Done."
    assert (hub.project.root / "src/billing/rate.py").read_text() == "RATE = 0.2\n"
    prompts = [r["prompt"] for r in fake.trace() if "prompt" in r]
    assert prompts[1] == "Use 20 percent."
    assert len([r for r in fake.trace() if "servers" in r]) == 1  # one session, kept open
    assert any(c["kind"] == "reply" for c in crossings(hub.project))


async def test_a_reply_crosses_with_stand_ins(
    hub: HubLaunch, user_config: UserConfig, fake: FakeDelegate
) -> None:
    setup(user_config, fake, [{"say": "Which key?"}], [{"say": "ok"}])
    async with driver(hub) as d:
        did = await delegate(d, scope=SCOPE)
        await wait_done(d, [did])
        await d.call("reply", id=did, text="Use AKIAZ7CUTOUTCANARY01 for it.", driver_model="m")
        await wait_done(d, [did])
    hub.project.assert_no_canary(fake.received())


async def test_a_reply_is_refused_when_there_is_no_open_session(
    hub: HubLaunch, user_config: UserConfig, fake: FakeDelegate
) -> None:
    setup(user_config, fake, [{"sleep": 30}], [{"say": "ok"}])
    async with driver(hub) as d:
        assert "no delegation 'd9'" in await d.refusal("reply", id="d9", text="x", driver_model="m")
        did = await delegate(d, scope=SCOPE)
        assert "still working" in await d.refusal("reply", id=did, text="x", driver_model="m")
        await d.call("cancel", id=did)
        await d.call("wait", ids=[did], timeout=30)
        assert "session is closed" in await d.refusal("reply", id=did, text="x", driver_model="m")
