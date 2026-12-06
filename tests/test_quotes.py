"""The quote check: the driver's own words that would cross (a brief, a consult, a reply) never quote a
protected file, whatever kind of data it holds, and a delegate never reads a passage copied out of one into a
`normal` file. The detectors catch values; this catches passages they have no detector for."""

from __future__ import annotations

from harness import Driver, FakeDelegate, HubLaunch, UserConfig, driver
from test_delegation import delegate, setup, wait_done

NOTES = (
    "Visit 2026-03-14\n"
    "Reports recurring panic attacks since the custody hearing in March.\n"
    "Started sertraline 50 mg daily; review in six weeks.\n"
)
QUOTE = "reports recurring panic attacks since the custody hearing"
SCOPE = {"write": ["src/billing/"], "read": ["examples/"]}


async def protect_notes(hub: HubLaunch, d: Driver) -> None:
    """A medical note no detector flags, raised to `sensitive` by the driver."""
    (hub.project.root / "records").mkdir(exist_ok=True)
    (hub.project.root / "records" / "visit-notes.txt").write_text(NOTES)
    await d.review_map()
    await d.call("classify", paths=["records/"], to="sensitive")


async def test_a_brief_quoting_a_protected_file_is_refused_and_names_its_source(
    hub: HubLaunch, user_config: UserConfig, fake: FakeDelegate
) -> None:
    setup(user_config, fake, [{"say": "done"}])
    async with driver(hub) as d:
        await protect_notes(hub, d)
        args = {"task": "t", "profile": "fake", "scope": SCOPE, "driver_model": "m"}
        brief = f"Write a summary tool. A note looks like: {QUOTE.upper()}, with a date line."
        error = await d.refusal("delegate", brief=brief, **args)
        assert "records/visit-notes.txt" in error and "line 2" in error
        assert "describe" in error  # what to do instead
        assert fake.trace() == []  # nothing crossed
        paraphrase = "Write a summary tool. A note has a date line, a line of symptoms and a medication line."
        did = await delegate(d, brief=paraphrase, task="t", scope=SCOPE)
        [done] = await wait_done(d, [did])
    assert done["type"] == "done"


async def test_a_consult_or_reply_quoting_a_protected_file_is_refused(
    hub: HubLaunch, user_config: UserConfig, fake: FakeDelegate
) -> None:
    setup(user_config, fake, [{"say": "Which fields?"}], [{"say": "ok"}])
    async with driver(hub) as d:
        await protect_notes(hub, d)
        question = f"How should I summarise a note like '{QUOTE}'?"
        base = {"task": "t", "profile": "fake", "driver_model": "m"}
        assert "records/visit-notes.txt" in await d.refusal("consult", question=question, **base)
        did = await delegate(d, task="t", scope=SCOPE)
        [asked] = await wait_done(d, [did])
        assert asked["summary"] == "Which fields?"
        text = "Started sertraline 50 mg daily; review in six weeks."
        assert "line 3" in await d.refusal("reply", id=did, text=text, driver_model="m")
        await d.call("reply", id=did, text="The date, the symptoms, and the medication.", driver_model="m")
        await wait_done(d, [did])
    assert "sertraline" not in fake.received() and "panic" not in fake.received()


async def test_a_normal_file_copying_a_protected_passage_is_not_read_out(
    hub: HubLaunch, user_config: UserConfig, fake: FakeDelegate
) -> None:
    read = {"call": "read", "args": {"filePath": "examples/sample-note.txt"}}
    setup(user_config, fake, [read, {"say": "done"}])
    async with driver(hub) as d:
        await protect_notes(hub, d)
        (hub.project.root / "examples").mkdir()
        made_up = f"Visit 2025-01-02\n{QUOTE.capitalize()} in March.\nStarted a vitamin.\n"
        (hub.project.root / "examples" / "sample-note.txt").write_text(made_up)
        did = await delegate(d, task="t", scope=SCOPE)
        await wait_done(d, [did])
    received = fake.received()
    assert "panic" not in received and "copies a passage of a protected file" in received
    assert "visit-notes" not in received  # nor where it's from


async def test_command_output_copying_a_protected_passage_is_not_passed_on(
    hub: HubLaunch, user_config: UserConfig, fake: FakeDelegate
) -> None:
    cat = {"call": "bash", "args": {"command": "cat examples/sample-note.txt", "description": "look"}}
    setup(user_config, fake, [cat, {"say": "done"}])
    async with driver(hub) as d:
        await protect_notes(hub, d)
        (hub.project.root / "examples").mkdir()
        (hub.project.root / "examples" / "sample-note.txt").write_text(f"{QUOTE.capitalize()}.\n")
        did = await delegate(d, task="t", scope={**SCOPE, "commands": ["cat *"]})
        await wait_done(d, [did])
    [call] = fake.calls()
    assert call["is_error"] and "copies a passage of a protected file" in call["reply"]
    assert "panic" not in fake.received() and "visit-notes" not in fake.received()


async def test_a_consult_file_copying_a_protected_passage_is_refused(
    hub: HubLaunch, user_config: UserConfig, fake: FakeDelegate
) -> None:
    setup(user_config, fake, [{"say": "ok"}])
    async with driver(hub) as d:
        await protect_notes(hub, d)
        (hub.project.root / "examples").mkdir()
        (hub.project.root / "examples" / "sample-note.txt").write_text(f"{QUOTE.capitalize()}.\n")
        base = {"task": "t", "profile": "fake", "question": "Summarise it?", "driver_model": "m"}
        error = await d.refusal("consult", files=["examples/sample-note.txt"], **base)
    assert "examples/sample-note.txt" in error and "records/visit-notes.txt" in error
    assert fake.trace() == []
