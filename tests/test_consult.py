"""Ticket 16: consult (R2.3, R2.9, R7.3)."""

from __future__ import annotations

from harness import TWO_PROFILES, Driver, FakeDelegate, HubLaunch, UserConfig, crossings, driver
from test_delegation import AUTO

KEY = "sk-cutout-canary-3f9a1c7e5b2d4086a1e9"


async def consult(d: Driver, question: str, **kw: object) -> str:
    if not d.map_reviewed:
        await d.review_map()
    args = {"task": "invoices", "profile": "fake", "question": question, "driver_model": "local-x", **kw}
    result = await d.call("consult", **args)
    return str(result["answer"])


async def test_a_consult_sends_no_canary_and_maps_the_answer_back(
    hub: HubLaunch, user_config: UserConfig, fake: FakeDelegate
) -> None:
    fake.script([{"say": "Rotate {{prompt:CUTOUT_SECRET_\\d+}} first, then update the config."}])
    user_config.write(TWO_PROFILES + fake.profile() + AUTO)
    async with driver(hub) as d:
        answer = await consult(d, f"Our payments key is {KEY}. How should we rotate it safely?")
    [prompt] = [r["prompt"] for r in fake.trace() if "prompt" in r]
    hub.project.assert_no_canary(prompt)
    assert "CUTOUT_SECRET_" in prompt
    assert answer == f"Rotate {KEY} first, then update the config."  # real values back, for local use
    [start] = [r for r in fake.trace() if "servers" in r]
    assert start["servers"] == []  # no proxied tools


async def test_text_files_can_go_along_but_raw_documents_are_refused(
    hub: HubLaunch, user_config: UserConfig, fake: FakeDelegate
) -> None:
    (hub.project.root / "scan.pdf").write_bytes(b"%PDF-1.7\n\x00\x01binary")
    fake.script([{"say": "ok"}])
    user_config.write(TWO_PROFILES + fake.profile() + AUTO)
    async with driver(hub) as d:
        await d.review_map()
        base = {"task": "t", "profile": "fake", "driver_model": "m"}
        error = await d.refusal("consult", question="What does this say?", files=["scan.pdf"], **base)
        assert "scan.pdf isn't text" in error
        error = await d.refusal("consult", question="see data:image/png;base64,iVBORw0KGgo=", **base)
        assert "raw documents" in error
        assert "secret" in await d.refusal("consult", question="Check this.", files=[".env"], **base)
        (hub.project.root / "notes.md").write_text("![scan](data:image/png;base64,iVBORw0KGgo=)\n")
        assert "isn't text" in await d.refusal("consult", question="Read it.", files=["notes.md"], **base)
        answer = await consult(d, "Is this test complete?", files=["tests/test_invoice.py"])
    assert answer == "ok"
    [prompt] = [r["prompt"] for r in fake.trace() if "prompt" in r]
    assert "def test_total" in prompt and "tests/test_invoice.py" in prompt


async def test_the_consult_is_logged_and_counted_in_the_ledger(
    hub: HubLaunch, user_config: UserConfig, fake: FakeDelegate
) -> None:
    fake.script([{"say": "ok"}])
    user_config.write(TWO_PROFILES + fake.profile() + AUTO)
    async with driver(hub) as d:
        await consult(d, f"Is {KEY} a live key?")
        disclosed = await d.call("disclosed", task="invoices")
    [record] = [r for r in crossings(hub.project) if r["kind"] == "consult"]
    assert record["driver_model"] == "local-x" and record["providers"] == ["fake-cloud"]
    hub.project.assert_no_canary(record["text"])
    assert disclosed["crossings"] == 1 and disclosed["stand_ins"] == {"SECRET": 1}
