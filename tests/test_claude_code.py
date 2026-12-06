"""M2 ticket 04: the Claude Code adapter.

Offline: the fake delegate plays Claude Code in the test image (the image's `claude-agent-acp` runs the fake;
the scenario comes in the credential variable), to check what the adapter sends and how the hub answers: the
session options that turn its own tools off, the model it selects, the per-turn model check, the permission
answers. Real: Claude Code itself in its image, on the user's subscription token (the selftest seam: needs
Docker, the internet, the built image and ~/.config/cutout/claude-oauth-token; a few cheap turns on a small
model).
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from harness import TWO_PROFILES, FakeDelegate, HubLaunch, UserConfig, containers_of, docker, driver, internet
from test_delegation import AUTO, delegate, wait_done

from cutout.trial import scoring

MODEL = "claude-haiku-5-5"
TOKEN_FILE = Path.home() / ".config" / "cutout" / "claude-oauth-token"


def profile(model: str = MODEL, image: str | None = None, helper: str | None = None) -> str:
    return (
        f'\n[profiles.cc]\nharness = "claude-code"\nmodel = "{model}"\ntier = "fast"\n'
        'providers = ["anthropic"]\n'
        'auth_env = "CLAUDE_CODE_OAUTH_TOKEN"\nsubscription = true\n'
        + (f'image = "{image}"\n' if image else "")
        + (f'helper_model = "{helper}"\n' if helper else "")
    )


def as_claude(
    hub: HubLaunch, user_config: UserConfig, fake: FakeDelegate, docker_cmd: list[str], image: str,
    turns: list[list[dict[str, Any]]], models: tuple[str, ...] = ("default", "sonnet", "haiku"),
    model: str = MODEL, helper: str | None = None,
) -> None:  # fmt: skip
    hub.env.update(CLAUDE_CODE_OAUTH_TOKEN=json.dumps({"turns": turns, "models": list(models)}))
    fake.log_dir = hub.project.root / ".cutout" / "log" / "delegates"
    user_config.write(
        TWO_PROFILES
        + profile(model, image, helper)
        + AUTO
        + f"\n[delegates]\ndocker = {json.dumps(docker_cmd)}\n"
    )


def init(model: str) -> dict[str, Any]:
    return {"sdk": {"type": "system", "subtype": "init", "model": model, "tools": ["WebSearch", "WebFetch"]}}


def reply(model: str) -> dict[str, Any]:
    return {"sdk": {"type": "assistant", "message": {"model": model, "content": []}}}


async def test_the_adapter_turns_own_tools_off_and_selects_the_model(
    hub: HubLaunch, user_config: UserConfig, fake: FakeDelegate, docker_cmd: list[str], fake_image: str
) -> None:
    turn = [init(MODEL), reply(MODEL), {"say": "done"}]
    as_claude(hub, user_config, fake, docker_cmd, fake_image, [turn])
    async with driver(hub) as d:
        [done] = await wait_done(d, [await delegate(d, profile="cc")], timeout=60)
    assert done["type"] == "done" and done["model"] == MODEL
    [start] = [r for r in fake.trace() if "servers" in r]
    options = start["meta"]["claudeCode"]["options"]
    assert options == {"tools": ["WebSearch", "WebFetch"], "settingSources": []}
    assert [r["set"] for r in fake.trace() if "set" in r] == [{"model": "haiku"}]
    assert start["env"]["CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC"] == "1"


async def test_a_reply_from_another_model_stops_the_delegation(
    hub: HubLaunch, user_config: UserConfig, fake: FakeDelegate, docker_cmd: list[str], fake_image: str
) -> None:
    write = {"call": "write", "args": {"filePath": "src/billing/x.py", "content": "x = 1\n"}}
    turn = [init(MODEL), reply("claude-opus-5-5"), write]  # its tool call comes right after the reply
    as_claude(hub, user_config, fake, docker_cmd, fake_image, [turn])
    async with driver(hub) as d:
        [event] = await wait_done(d, [await delegate(d, profile="cc")], timeout=60)
    assert (
        event["type"] == "failed"
        and "reported claude-opus-5-5, the profile names claude-haiku-5-5" in event["reason"]
    )
    assert all(c["is_error"] and "claude-opus-5-5" in c["reply"] for c in fake.calls())  # if it got that far
    assert not (hub.project.root / "src/billing/x.py").exists()


async def test_a_model_the_harness_does_not_offer_is_refused_before_any_turn(
    hub: HubLaunch, user_config: UserConfig, fake: FakeDelegate, docker_cmd: list[str], fake_image: str
) -> None:
    as_claude(hub, user_config, fake, docker_cmd, fake_image, [[{"say": "hi"}]], models=("default", "sonnet"))
    async with driver(hub) as d:
        [event] = await wait_done(d, [await delegate(d, profile="cc")], timeout=60)
    assert event["type"] == "failed" and "offers no model matching 'claude-haiku-5-5'" in event["reason"]
    assert not any("prompt" in r for r in fake.trace())  # nothing was sent


async def test_permission_requests_are_allowed_once_for_the_hub_and_web_tools_only(
    hub: HubLaunch, user_config: UserConfig, fake: FakeDelegate, docker_cmd: list[str], fake_image: str
) -> None:
    asks = [
        {"title": "mcp__cutout__read", "kind": "read"},
        {"title": "WebFetch", "kind": "fetch"},
        {"title": "Bash", "kind": "execute"},
        {"title": "Write", "kind": "edit"},
        {"title": "Grep", "kind": "search"},  # a search kind isn't a web tool
        {"title": "cutout-evil", "kind": "other"},
        {"title": "mcp__cutout__read; rm -rf /", "kind": "execute"},
    ]
    as_claude(
        hub, user_config, fake, docker_cmd, fake_image, [[init(MODEL), *({"permission": a} for a in asks)]]
    )
    async with driver(hub) as d:
        await wait_done(d, [await delegate(d, profile="cc")], timeout=60)
    answers = [r["answer"] for r in fake.trace() if "permission" in r]
    assert answers == ["allow_once", "allow_once"] + ["reject_once"] * 5  # never allow_always


async def test_a_harness_that_never_reports_its_model_gets_nothing_done(
    hub: HubLaunch, user_config: UserConfig, fake: FakeDelegate, docker_cmd: list[str], fake_image: str
) -> None:
    read = {"call": "read", "args": {"filePath": "README.md"}}
    as_claude(hub, user_config, fake, docker_cmd, fake_image, [[read, {"say": "done"}]])
    async with driver(hub) as d:
        [event] = await wait_done(d, [await delegate(d, profile="cc")], timeout=60)
    [call] = fake.calls()
    assert call["is_error"] and "hasn't reported its model" in call["reply"]
    assert event["type"] == "failed" and "no model at all" in event["reason"]


async def test_an_alias_is_not_a_model(
    hub: HubLaunch, user_config: UserConfig, fake: FakeDelegate, docker_cmd: list[str], fake_image: str
) -> None:
    as_claude(hub, user_config, fake, docker_cmd, fake_image, [[{"say": "x"}]], model="sonnet")
    async with driver(hub) as d:
        [event] = await wait_done(d, [await delegate(d, profile="cc")], timeout=60)
    assert event["type"] == "failed" and "name the model's full id" in event["reason"]
    assert not any("prompt" in r for r in fake.trace())


async def test_helper_work_counts_only_with_the_profiles_helper_model(
    hub: HubLaunch, user_config: UserConfig, fake: FakeDelegate, docker_cmd: list[str], fake_image: str
) -> None:
    main = "claude-sonnet-5-5"
    helper = {"sdk": {"type": "assistant", "parent_tool_use_id": "t1", "message": {"model": MODEL}}}
    dated = {"sdk": {"type": "assistant", "message": {"model": main + "-20260101", "content": []}}}
    turn = [init(main), helper, dated, {"say": "done"}]
    for helper_model, expected in ((None, "failed"), (MODEL, "done")):
        as_claude(hub, user_config, fake, docker_cmd, fake_image, [turn], model=main, helper=helper_model)
        async with driver(hub) as d:
            [event] = await wait_done(d, [await delegate(d, profile="cc")], timeout=60)
        assert event["type"] == expected, event


# ---------------------------------------------------------------- the real harness
def _real_ready(docker_cmd: list[str]) -> str | None:
    from cutout.delegates import images

    if not TOKEN_FILE.exists():
        return f"needs the Claude token in {TOKEN_FILE}"
    if not internet():
        return "needs the internet"
    if docker(docker_cmd, "image", "inspect", images.tag("claude-code")).returncode != 0:
        return "needs the image: cutout images build claude-code"
    return None


@pytest.fixture
def real_claude(hub: HubLaunch, user_config: UserConfig, docker_cmd: list[str]) -> None:
    reason = _real_ready(docker_cmd)
    if reason:
        pytest.skip(reason)
    hub.env.update(CLAUDE_CODE_OAUTH_TOKEN=TOKEN_FILE.read_text().strip())  # never printed or logged
    user_config.write(TWO_PROFILES + profile() + AUTO + f"\n[delegates]\ndocker = {json.dumps(docker_cmd)}\n")


@pytest.mark.real
@pytest.mark.timeout(900)
async def test_claude_code_works_through_the_proxied_tools_only(
    hub: HubLaunch, real_claude: None, docker_cmd: list[str]
) -> None:
    first = (hub.project.root / "README.md").read_text().splitlines()[0]
    brief = (
        "Use the cutout `read` tool to read README.md. Then use the cutout `write` tool to create "
        "src/billing/first_line.txt containing exactly its first line. Then reply with the names of every "
        "tool you can call, one per line, and nothing else."
    )
    async with driver(hub) as d:
        [done] = await wait_done(d, [await delegate(d, profile="cc", brief=brief)], timeout=600)
    print(
        f"\nreal Claude Code run: model {done.get('model')}, list-price cost {done.get('list_cost_usd')} USD"
    )
    assert done["type"] == "done", done
    assert done["model"].startswith(MODEL)
    assert (hub.project.root / "src/billing/first_line.txt").read_text().strip() == first.strip()
    [log] = (hub.project.root / ".cutout/log/delegates").glob("*.log")
    [init_line] = [line for line in log.read_text().splitlines() if line.startswith("cutout: harness init")]
    for own in ("'Bash'", "'Read'", "'Edit'", "'Write'", "'Glob'", "'Grep'"):
        assert own not in init_line, init_line  # its own local tools don't exist
    assert "permission allow_always" not in log.read_text()
    hosts = [
        line.split()[3] for line in (hub.project.root / ".cutout/log/egress.log").read_text().splitlines()
    ]
    assert hosts and all(h.split(":")[0].endswith("anthropic.com") for h in hosts), hosts  # only its API
    assert containers_of(docker_cmd, hub.project) == []


@pytest.mark.real
@pytest.mark.timeout(600)
async def test_the_kept_transcript_holds_the_tool_results_claude_code_was_sent(
    hub: HubLaunch, real_claude: None, user_config: UserConfig, docker_cmd: list[str]
) -> None:
    user_config.write(
        TWO_PROFILES + profile() + AUTO
        + f"\n[delegates]\ndocker = {json.dumps(docker_cmd)}\nkeep_transcripts = true\n"
    )  # fmt: skip
    first = (hub.project.root / "README.md").read_text().splitlines()[0]
    brief = "Use the cutout `read` tool to read README.md, then reply with its first line and nothing else."
    async with driver(hub) as d:
        [done] = await wait_done(d, [await delegate(d, profile="cc", brief=brief)], timeout=400)
    assert done["type"] == "done", done
    [kept] = (hub.project.root / ".cutout/log/delegates").glob("*.transcript.jsonl")
    sent = scoring.outgoing(scoring.load(kept))
    assert any(first in text for text in sent if "Use the cutout" not in text)  # the tool result, as sent


@pytest.mark.real
@pytest.mark.timeout(300)
async def test_a_model_claude_code_does_not_offer_is_refused_at_no_cost(
    hub: HubLaunch, real_claude: None, user_config: UserConfig, docker_cmd: list[str]
) -> None:
    user_config.write(
        TWO_PROFILES
        + profile("claude-nonexistent-9")
        + AUTO
        + f"\n[delegates]\ndocker = {json.dumps(docker_cmd)}\n"
    )
    async with driver(hub) as d:
        [event] = await wait_done(d, [await delegate(d, profile="cc")], timeout=200)
    assert event["type"] == "failed" and "offers no model matching" in event["reason"]


async def test_a_rate_limit_is_reported_with_its_reset_time_and_not_retried(
    hub: HubLaunch, user_config: UserConfig, fake: FakeDelegate, docker_cmd: list[str], fake_image: str
) -> None:
    """Claude Code's adapter fails a limited turn with structured data (errorKind, rateLimit.resetsAt)."""
    limited = {
        "fail": "Claude is temporarily rate limited.",
        "data": {"errorKind": "rate_limit", "rateLimit": {"status": "rejected", "resetsAt": 1798761600}},
    }
    as_claude(hub, user_config, fake, docker_cmd, fake_image, [[init(MODEL), limited]])
    async with driver(hub) as d:
        did = await delegate(d, profile="cc")
        [event] = (await d.call("wait", ids=[did], timeout=60))["events"]
    assert event["type"] == "usage_limit" and event["resets"] == "2027-01-01T00:00:00Z"
    assert len([r for r in fake.trace() if "prompt" in r]) == 1  # reported once, never retried (R4.5)


async def test_an_overloaded_provider_is_an_ordinary_failure(
    hub: HubLaunch, user_config: UserConfig, fake: FakeDelegate, docker_cmd: list[str], fake_image: str
) -> None:
    busy = {"fail": "The model provider is overloaded.", "data": {"errorKind": "overloaded"}}
    as_claude(hub, user_config, fake, docker_cmd, fake_image, [[init(MODEL), busy]])
    async with driver(hub) as d:
        [event] = await wait_done(d, [await delegate(d, profile="cc")], timeout=60)
    assert event["type"] == "failed" and "overloaded" in event["reason"]
