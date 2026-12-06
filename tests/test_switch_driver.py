"""Ticket 18: switching the driver model mid-task (R1.5; architecture §5.5)."""

from __future__ import annotations

from typing import Any

from harness import TWO_PROFILES, FakeDelegate, HubLaunch, UserConfig, crossings, driver
from test_delegation import AUTO, delegate


def read(path: str) -> dict[str, Any]:
    return {"call": "read", "args": {"filePath": path}}


async def test_a_new_driver_model_picks_up_where_the_old_one_left(
    hub: HubLaunch, user_config: UserConfig, fake: FakeDelegate
) -> None:
    fake.script([read("config/settings.toml"), read("tests/test_invoice.py"), read("config/settings.toml")])
    # lowered to normal, so the only request is the read outside the scope; its secrets still get stand-ins
    user_config.write(TWO_PROFILES + fake.profile() + AUTO + '\n[rules]\nnormal = ["config/settings.toml"]\n')
    async with driver(hub) as d:
        did = await delegate(
            d, scope={"write": ["config/"], "read": ["README.md"]}, driver_model="small-model"
        )
        events: list[dict[str, Any]] = []
        for _ in range(20):  # the old model waits; the request comes, and then the user switches models
            events += (await d.call("wait", ids=[did], timeout=1))["events"]
            if events:
                break
        [request] = events
        # the new model: it reconnects to the same hub with nothing but what `wait` gives it
        later = await d.call("wait", ids=[], timeout=1, driver_model="bigger-model")
        assert later["running"] == [did] and later["waiting"][0]["request"] == request["request"]
        await d.call(
            "approve",
            request_id=request["request"],
            choice="once",
            text=request["text"],
            driver_model="bigger-model",
        )
        done: list[dict[str, Any]] = []
        for _ in range(20):
            done += (await d.call("wait", ids=[did], timeout=1, driver_model="bigger-model"))["events"]
            if any(e["type"] == "done" for e in done):
                break
    first, _, third = [c["reply"] for c in fake.calls()]
    assert first == third  # the same stand-ins before and after the switch
    models = [
        (r["kind"], r.get("tool"), r["driver_model"])
        for r in crossings(hub.project)
        if r["kind"] != "request"
    ]
    assert models[0] == ("brief", None, "small-model")
    assert models[-1] == ("tool_result", "read", "bigger-model")
