"""M2 ticket 09: direct-API profiles (R11.1). The hub drives a cloud model's API itself; the model's only
tools are the proxied tools, so the same checks, stand-ins, log, ledger and budgets apply.

A scripted fake API (tests/fake_api.py) plays Anthropic's Messages API and an OpenAI-compatible API.
"""

from __future__ import annotations

import json
import socket
import subprocess
import sys
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
from harness import TWO_PROFILES, HubLaunch, UserConfig, crossings, driver
from test_delegation import delegate, wait_done

FAKE_API = Path(__file__).with_name("fake_api.py")
MODEL = "claude-haiku-5-5"
ALL_DETECTORS = '\n[project]\nmode = "auto"\n'


@dataclass
class FakeApi:
    port: int
    dir: Path

    def script(self, *steps: dict[str, Any]) -> None:
        (self.dir / "script.json").write_text(json.dumps(list(steps)))

    def requests(self) -> list[dict[str, Any]]:
        log = self.dir / "log.jsonl"
        return [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []

    def profile(self, api: str = "anthropic", model: str = MODEL) -> str:
        url = f"http://127.0.0.1:{self.port}" + ("/v1" if api == "openai" else "")
        return (
            f'\n[profiles.api]\nharness = "api"\napi = "{api}"\nbase_url = "{url}"\nmodel = "{model}"\n'
            'tier = "fast"\nproviders = ["anthropic"]\nauth_env = "FAKE_API_KEY"\n'
            "price_in = 1\nprice_out = 5\n"
        )


@pytest.fixture
def fake_api(tmp_path: Path) -> Iterator[FakeApi]:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    folder = tmp_path / "fake-api"
    folder.mkdir()
    api = FakeApi(port, folder)
    api.script()
    proc = subprocess.Popen(
        [sys.executable, str(FAKE_API), str(port), str(folder / "script.json"), str(folder / "log.jsonl")]
    )
    for _ in range(100):
        try:
            socket.create_connection(("127.0.0.1", port), timeout=1).close()
            break
        except OSError:
            subprocess.run(["sleep", "0.1"], timeout=5)
    yield api
    proc.terminate()
    proc.wait(timeout=10)


def setup(hub: HubLaunch, user_config: UserConfig, fake_api: FakeApi, *steps: dict[str, Any],
          api: str = "anthropic", model: str = MODEL) -> None:  # fmt: skip
    hub.env.update(FAKE_API_KEY="key-for-the-api")
    fake_api.script(*steps)
    user_config.write(TWO_PROFILES + fake_api.profile(api, model) + ALL_DETECTORS)


def sent(fake_api: FakeApi) -> str:
    """Everything the API received."""
    return "\n".join(json.dumps(r["body"]) for r in fake_api.requests())


@pytest.mark.parametrize("api", ["anthropic", "openai"])
async def test_the_model_works_through_the_proxied_tools_only(
    hub: HubLaunch, user_config: UserConfig, fake_api: FakeApi, api: str
) -> None:
    setup(
        hub, user_config, fake_api,
        {"tool": "read", "args": {"filePath": "data/customers.csv"}},
        {"tool": "write", "args": {"filePath": "src/billing/note.txt", "content": "checked"}},
        {"text": "Done: wrote the note."},
        api=api,
    )  # fmt: skip
    async with driver(hub) as d:
        [done] = await wait_done(
            d, [await delegate(d, profile="api", scope={"write": ["src/"], "read": ["data/"]})]
        )
    assert done["type"] == "done" and done["summary"].endswith("Done: wrote the note.")
    assert (hub.project.root / "src/billing/note.txt").read_text() == "checked"
    requests = fake_api.requests()
    first = requests[0]["body"]
    offered = {t.get("name") or t["function"]["name"] for t in first["tools"]}
    assert {"read", "write"} <= offered  # the hub's proxied tools (its `bash` runs in the sandbox)
    assert "only through the tools" in json.dumps(first["messages"]) or "scope" in json.dumps(
        first["messages"]
    )
    hub.project.assert_no_canary(sent(fake_api))  # the file crossed with stand-ins
    assert "Okonkwo" not in sent(fake_api)
    assert any(c["kind"] == "brief" for c in crossings(hub.project))
    assert done["cost"]["usd"] == pytest.approx(3 * (100 * 1 + 50 * 5) / 1e6)


async def test_a_reply_from_another_model_stops_before_its_tool_call_runs(
    hub: HubLaunch, user_config: UserConfig, fake_api: FakeApi
) -> None:
    setup(
        hub, user_config, fake_api,
        {"tool": "write", "args": {"filePath": "src/billing/x.py", "content": "x = 1\n"},
         "model": "claude-opus-5-5"},
    )  # fmt: skip
    async with driver(hub) as d:
        [event] = await wait_done(d, [await delegate(d, profile="api", scope={"write": ["src/"]})])
    assert event["type"] == "failed" and "claude-opus-5-5" in event["reason"]
    assert not (hub.project.root / "src/billing/x.py").exists()
    assert len(fake_api.requests()) == 1


@pytest.mark.parametrize("api", ["anthropic", "openai"])
async def test_a_consult_is_one_call_with_no_tools(
    hub: HubLaunch, user_config: UserConfig, fake_api: FakeApi, api: str
) -> None:
    setup(hub, user_config, fake_api, {"text": "Use a lookup table."}, api=api)
    async with driver(hub) as d:
        await d.review_map()
        answer = await d.call(
            "consult", task="t", profile="api", question="How to map tax codes?", driver_model="m"
        )
    assert answer["answer"] == "Use a lookup table." and answer["model"] == MODEL
    [request] = fake_api.requests()
    assert "tools" not in request["body"]


async def test_the_key_goes_only_to_the_api(
    hub: HubLaunch, user_config: UserConfig, fake_api: FakeApi
) -> None:
    setup(hub, user_config, fake_api, {"text": "ok"})
    async with driver(hub) as d:
        await wait_done(d, [await delegate(d, profile="api", scope={"write": ["src/"]})])
    assert "key-for-the-api" not in sent(fake_api)  # not in any message
    log = "\n".join(p.read_text() for p in (hub.project.root / ".cutout").rglob("*") if p.is_file())
    assert "key-for-the-api" not in log  # nor in the project state


def test_an_api_profile_is_checked_with_the_config(hub: HubLaunch, user_config: UserConfig) -> None:
    user_config.write(
        TWO_PROFILES + '\n[profiles.bad]\nharness = "api"\napi = "openai"\nmodel = "m"\ntier = "t"\n'
        'providers = ["x"]\nauth_env = "K"\nprice_in = 1\nprice_out = 1\n'
    )
    refused = hub.refused()
    assert refused.returncode != 0 and "base_url" in refused.stderr


@pytest.mark.real
@pytest.mark.timeout(600)
async def test_a_real_openai_compatible_api_works_through_the_proxied_tools(
    hub: HubLaunch, user_config: UserConfig
) -> None:
    from harness import internet
    from test_opencode_cloud import openrouter_key

    key = openrouter_key()
    if key is None or not internet():
        pytest.skip("needs an OpenRouter key and the internet")
    hub.env.update(OPENROUTER_API_KEY=key)  # never printed or logged
    user_config.write(
        TWO_PROFILES
        + '\n[profiles.or]\nharness = "api"\napi = "openai"\nbase_url = "https://openrouter.ai/api/v1"\n'
        'model = "z-ai/glm-5.3-flash"\ntier = "fast"\nproviders = ["openrouter", "z-ai"]\n'
        'auth_env = "OPENROUTER_API_KEY"\nprice_in = 0.1\nprice_out = 0.4\n' + ALL_DETECTORS
    )
    first = (hub.project.root / "README.md").read_text().splitlines()[0]
    brief = (
        "Use the `read` tool to read README.md. Then use the `write` tool to create "
        "src/billing/first_line.txt containing exactly its first line. Then reply with one word: done."
    )
    async with driver(hub) as d:
        scope = {"write": ["src/"], "read": ["README.md"]}
        [done] = await wait_done(d, [await delegate(d, profile="or", brief=brief, scope=scope)], 300)
    print(f"\nreal direct-API run: {done.get('model')}, {done.get('cost')}, says {done.get('summary')!r}")
    assert done["type"] == "done", done
    assert (hub.project.root / "src/billing/first_line.txt").read_text().strip() == first.strip()


@pytest.mark.parametrize("api", ["anthropic", "openai"])
async def test_a_usage_limit_is_reported_with_its_reset_and_not_retried(
    hub: HubLaunch, user_config: UserConfig, fake_api: FakeApi, api: str
) -> None:
    setup(hub, user_config, fake_api, {"status": 429}, {"text": "never reached"}, api=api)
    async with driver(hub) as d:
        did = await delegate(d, profile="api", scope={"write": ["src/"]})
        [event] = (await d.call("wait", ids=[did], timeout=60))["events"]
    assert event["type"] == "usage_limit" and event["resets"] == "in 30 seconds"
    assert len(fake_api.requests()) == 1  # no retry (R4.5)


@pytest.mark.parametrize("api", ["anthropic", "openai"])
async def test_a_cut_off_reply_does_not_run_its_tool_call(
    hub: HubLaunch, user_config: UserConfig, fake_api: FakeApi, api: str
) -> None:
    write = {"tool": "write", "args": {"filePath": "src/billing/x.py", "content": "x = 1\n"}, "cut": True}
    setup(hub, user_config, fake_api, write, api=api)
    async with driver(hub) as d:
        [done] = await wait_done(d, [await delegate(d, profile="api", scope={"write": ["src/"]})])
    assert done["stop"] == "max_tokens" and not (hub.project.root / "src/billing/x.py").exists()


async def test_arguments_that_are_not_an_object_are_not_run(
    hub: HubLaunch, user_config: UserConfig, fake_api: FakeApi
) -> None:
    broken = {"tool": "write", "raw": '{"filePath": "src/billing/x.py", "cont'}
    setup(hub, user_config, fake_api, broken, {"text": "done"}, api="openai")
    async with driver(hub) as d:
        await wait_done(d, [await delegate(d, profile="api", scope={"write": ["src/"]})])
    assert not (hub.project.root / "src/billing/x.py").exists()
    second = json.dumps(fake_api.requests()[1]["body"]["messages"])
    assert "the arguments weren't a JSON object" in second


async def test_the_check_sequence_applies_to_the_models_calls(
    hub: HubLaunch, user_config: UserConfig, fake_api: FakeApi
) -> None:
    setup(
        hub, user_config, fake_api,
        {"tool": "read", "args": {"filePath": ".env"}},
        {"tool": "write", "args": {"filePath": "cutout.toml", "content": "[project]\n"}},
        {"text": "done"},
    )  # fmt: skip
    async with driver(hub) as d:
        await wait_done(d, [await delegate(d, profile="api", scope={"write": ["."]})])
    hub.project.assert_no_canary(sent(fake_api))  # the secret file wasn't served
    assert (
        not (hub.project.root / "cutout.toml").exists()
        or (hub.project.root / "cutout.toml").read_text() != "[project]\n"
    )
    assert "refused" in sent(fake_api)


def test_a_subscription_cannot_be_a_direct_api_profile(hub: HubLaunch, user_config: UserConfig) -> None:
    user_config.write(
        TWO_PROFILES + '\n[profiles.bad]\nharness = "api"\napi = "anthropic"\nmodel = "m"\ntier = "t"\n'
        'providers = ["anthropic"]\nauth_env = "K"\nsubscription = true\n'
    )
    refused = hub.refused()
    assert refused.returncode != 0 and "R4.6" in refused.stderr
