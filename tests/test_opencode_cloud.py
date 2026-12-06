"""M2 ticket 05: the OpenCode Cloud adapter.

Offline: the fake delegate plays OpenCode in the test image (the image's `opencode` runs the fake; the
scenario comes in the credential variable), to check the config the adapter gives OpenCode and the model it
selects.
Real (`pytest -m real`): OpenCode itself in its image on an OpenRouter model, with the user's own OpenRouter
key (from OPENROUTER_API_KEY, or the user's OpenCode config); a few cheap turns.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

import pytest
from harness import TWO_PROFILES, FakeDelegate, HubLaunch, UserConfig, containers_of, docker, driver, internet
from test_delegation import AUTO, delegate, wait_done

from cutout.driver_check import read_jsonc

MODEL = "z-ai/glm-5.3-flash"
OFFERED = ("cloud/delegate",)
CATALOGUE = ("cloud/delegate", "opencode/some-free-model", "openrouter/another/model")


def profile(var: str, model: str = MODEL, image: str | None = None) -> str:
    return (
        f'\n[profiles.oc]\nharness = "opencode"\nmodel = "{model}"\ntier = "fast"\n'
        f'providers = ["openrouter", "z-ai"]\nauth_env = "{var}"\nbase_url = "https://openrouter.ai/api/v1"\n'
        "price_in = 0.1\nprice_out = 0.4\n" + (f'image = "{image}"\n' if image else "")
    )


def as_opencode(
    hub: HubLaunch, user_config: UserConfig, fake: FakeDelegate, docker_cmd: list[str], image: str,
    turns: list[list[dict[str, Any]]], models: tuple[str, ...] = OFFERED,
) -> None:  # fmt: skip
    hub.env.update(CUTOUT_TEST_SCENARIO=json.dumps({"turns": turns, "models": list(models)}))
    fake.log_dir = hub.project.root / ".cutout" / "log" / "delegates"
    user_config.write(
        TWO_PROFILES + profile("CUTOUT_TEST_SCENARIO", image=image) + AUTO
        + f"\n[delegates]\ndocker = {json.dumps(docker_cmd)}\n"
    )  # fmt: skip


async def test_opencode_gets_an_allowlist_one_provider_and_the_key_by_name(
    hub: HubLaunch, user_config: UserConfig, fake: FakeDelegate, docker_cmd: list[str], fake_image: str
) -> None:
    as_opencode(hub, user_config, fake, docker_cmd, fake_image, [[{"say": "done"}]])
    async with driver(hub) as d:
        [done] = await wait_done(d, [await delegate(d, profile="oc")], timeout=60)
    assert done["type"] == "done"
    [start] = [r for r in fake.trace() if "servers" in r]
    config = json.loads(start["env"]["OPENCODE_CONFIG_CONTENT"])
    assert config["permissions"][0] == {"action": "*", "resource": "*", "effect": "deny"}  # deny first
    allowed = {p["action"] for p in config["permissions"] if p["effect"] == "allow"}
    assert allowed == {"webfetch", "websearch", "execute", "cutout_*"}
    assert config["automations"] is False and config["enabled_providers"] == ["cloud"]
    provider = config["providers"]["cloud"]
    assert (
        provider["settings"]["apiKey"] == "{env:CUTOUT_TEST_SCENARIO}"
    )  # the variable's name, not its value
    assert provider["models"]["delegate"]["modelID"] == MODEL
    assert [r["set"] for r in fake.trace() if "set" in r] == [{"model": "cloud/delegate"}]


async def test_models_of_other_providers_on_offer_stop_it_before_anything_is_sent(
    hub: HubLaunch, user_config: UserConfig, fake: FakeDelegate, docker_cmd: list[str], fake_image: str
) -> None:
    """`enabled_providers` must hold: if the whole public catalogue is on offer, nothing is delegated."""
    as_opencode(hub, user_config, fake, docker_cmd, fake_image, [[{"say": "x"}]], models=CATALOGUE)
    async with driver(hub) as d:
        [event] = await wait_done(d, [await delegate(d, profile="oc")], timeout=60)
    assert event["type"] == "failed" and "outside the profile's provider" in event["reason"]
    assert not any("prompt" in r for r in fake.trace())


async def test_without_its_provider_on_offer_nothing_is_sent(
    hub: HubLaunch, user_config: UserConfig, fake: FakeDelegate, docker_cmd: list[str], fake_image: str
) -> None:
    as_opencode(hub, user_config, fake, docker_cmd, fake_image, [[{"say": "x"}]], models=("cloud/other",))
    async with driver(hub) as d:
        [event] = await wait_done(d, [await delegate(d, profile="oc")], timeout=60)
    assert event["type"] == "failed" and "offers no model matching 'cloud/delegate'" in event["reason"]
    assert not any("prompt" in r for r in fake.trace())


# ---------------------------------------------------------------- the real harness
def openrouter_key() -> str | None:
    """The user's OpenRouter key: OPENROUTER_API_KEY, or a provider on openrouter.ai in their OpenCode config.
    Read at run time, never copied."""
    if os.environ.get("OPENROUTER_API_KEY"):
        return os.environ["OPENROUTER_API_KEY"]
    path = Path.home() / ".config" / "opencode" / "opencode.json"
    try:
        config = read_jsonc(path)
    except (OSError, ValueError):
        return None
    for provider in (config.get("providers") or config.get("provider") or {}).values():
        settings = provider.get("settings") or provider.get("options") or {}
        key = settings.get("apiKey")
        if "openrouter.ai" in str(settings.get("baseURL", "")) and isinstance(key, str):
            if key.startswith("{env:"):
                return os.environ.get(key[5:-1])
            return key
    return None


@pytest.fixture
def real_opencode(hub: HubLaunch, user_config: UserConfig, docker_cmd: list[str]) -> None:
    from cutout.delegates import images

    key = openrouter_key()
    if key is None:
        pytest.skip("needs an OpenRouter key")
    if not internet():
        pytest.skip("needs the internet")
    if docker(docker_cmd, "image", "inspect", images.tag("opencode")).returncode != 0:
        pytest.skip("needs the image: cutout images build opencode")
    hub.env.update(OPENROUTER_API_KEY=key)  # never printed or logged
    user_config.write(
        TWO_PROFILES
        + profile("OPENROUTER_API_KEY")
        + AUTO
        + f"\n[delegates]\ndocker = {json.dumps(docker_cmd)}\n"
    )


@pytest.mark.real
@pytest.mark.timeout(900)
async def test_opencode_works_through_the_proxied_tools_only(
    hub: HubLaunch, real_opencode: None, docker_cmd: list[str]
) -> None:
    first = (hub.project.root / "README.md").read_text().splitlines()[0]
    brief = (
        "Use the cutout `read` tool to read README.md. Then use the cutout `write` tool to create "
        "src/billing/first_line.txt containing exactly its first line. Then reply with one word: done."
    )
    async with driver(hub) as d:
        [done] = await wait_done(d, [await delegate(d, profile="oc", brief=brief)], timeout=600)
    print(f"\nreal OpenCode run: {done.get('cost')}")
    assert done["type"] == "done", done
    assert (hub.project.root / "src/billing/first_line.txt").read_text().strip() == first.strip()
    log = (hub.project.root / ".cutout/log/egress.log").read_text().splitlines()
    hosts = {line.split()[3].split(":")[0] for line in log if " ALLOW " in line}
    assert hosts <= {"openrouter.ai", "models.opencode.ai"}, hosts  # its model API and catalogue only
    assert containers_of(docker_cmd, hub.project) == []
