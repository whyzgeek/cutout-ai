"""Ticket 02: the hub refuses to work if the driver harness's dedicated config can use a cloud model (R9.7).

The dedicated config is an OPENCODE_CONFIG_DIR with `enabled_providers` listing only local providers (M0
findings, architecture §5.4). Which providers count as local comes from the user config's `[driver]` section.
"""

from __future__ import annotations

import copy
from typing import Any

import pytest
from harness import LOCAL_DRIVER_CONFIG, TWO_PROFILES, DriverConfig, HubLaunch, UserConfig, driver

CLOUD_PROVIDER = {"name": "a model router", "package": "@opencode/ai/providers/openai-compatible"}


def changed(**changes: Any) -> dict[str, Any]:
    config = copy.deepcopy(LOCAL_DRIVER_CONFIG)
    for key, value in changes.items():
        if value is None:
            del config[key]
        else:
            config[key] = value
    return config


async def test_a_driver_config_with_only_local_providers_starts(
    hub: HubLaunch, user_config: UserConfig
) -> None:
    user_config.write(TWO_PROFILES)
    async with driver(hub) as d:
        assert "profiles" in await d.tool_names()


async def test_local_agents_and_jsonc_comments_are_fine(
    hub: HubLaunch, user_config: UserConfig, driver_config: DriverConfig
) -> None:
    (driver_config.dir / "opencode.json").unlink()
    driver_config.write(
        '// the driver\'s own config\n{\n  "model": "local/driver", /* the default */\n'
        '  "enabled_providers": ["local",],\n'
        '  "agents": {"reviewer": {"model": {"providerID": "local", "model": "driver"}}},\n'
        '  "providers": {"local": {"name": "http://not-a-comment"}},\n}\n',
        name="opencode.jsonc",
    )
    driver_config.write_agent("helper", 'mode: subagent\nmodel: "local/driver"')
    user_config.write(TWO_PROFILES)
    async with driver(hub) as d:
        assert "profiles" in await d.tool_names()


@pytest.mark.parametrize(
    ("config", "expected"),
    [
        (changed(enabled_providers=None), "no `enabled_providers` allowlist"),
        (changed(enabled_providers=["local", "openrouter"]), "enabled_providers: 'openrouter' is not local"),
        (
            changed(providers={**LOCAL_DRIVER_CONFIG["providers"], "openrouter": CLOUD_PROVIDER}),
            "providers.openrouter: 'openrouter' is not local",
        ),
        (
            changed(provider={"openrouter": CLOUD_PROVIDER}),
            "provider.openrouter: 'openrouter' is not local",
        ),
        (
            changed(model="opencode/some-free-model"),
            "model: 'opencode/some-free-model' is not on a local provider",
        ),
        (
            changed(small_model="anthropic/claude-haiku"),
            "small_model: 'anthropic/claude-haiku' is not on a local",
        ),
        (
            changed(agents={"general": {"model": {"providerID": "openai", "model": "gpt-x"}}}),
            "agents.general.model: 'openai/gpt-x' is not on a local provider",
        ),
        (
            changed(agent={"build": {"model": "openrouter/big-model"}}),
            "agent.build.model: 'openrouter/big-model' is not on a local provider",
        ),
        (
            changed(mode={"plan": {"model": "openrouter/big-model"}}),
            "mode.plan.model: 'openrouter/big-model'",
        ),
        ("{ not json", "not valid JSON"),
    ],
)
def test_a_driver_config_that_can_reach_a_cloud_model_is_refused_naming_it(
    hub: HubLaunch, user_config: UserConfig, driver_config: DriverConfig, config: Any, expected: str
) -> None:
    user_config.write(TWO_PROFILES)
    path = driver_config.write(config)
    err = hub.refused().stderr
    assert "refusing to start" in err and str(path) in err and expected in err, err


@pytest.mark.parametrize(
    "folder", ["agents", "agent", "modes", "mode", "agents/review", "commands", "command"]
)
def test_an_agent_file_on_a_cloud_model_is_refused_naming_it(
    hub: HubLaunch, user_config: UserConfig, driver_config: DriverConfig, folder: str
) -> None:
    user_config.write(TWO_PROFILES)
    path = driver_config.write_agent("researcher", "mode: subagent\nmodel: openrouter/big-model", folder)
    err = hub.refused().stderr
    assert f"{path}: model: 'openrouter/big-model' is not on a local provider" in err, err


def test_local_providers_come_from_the_user_config(
    hub: HubLaunch, user_config: UserConfig, driver_config: DriverConfig
) -> None:
    user_config.write(
        f'[driver]\nconfig_dir = "{driver_config.dir}"\nlocal_providers = ["other-local"]\n\n' + TWO_PROFILES,
        driver_section=False,
    )
    assert "enabled_providers: 'local' is not local" in hub.refused().stderr


@pytest.mark.parametrize(
    ("driver_section", "expected"),
    [
        ("", "driver: Field required"),
        ('[driver]\nconfig_dir = "{dir}/empty"\nlocal_providers = ["local"]\n', "no opencode.json"),
        ('[driver]\nconfig_dir = "{dir}"\nlocal_providers = []\n', "driver.local_providers"),
    ],
)
def test_a_missing_driver_config_is_refused(
    hub: HubLaunch, user_config: UserConfig, driver_config: DriverConfig, driver_section: str, expected: str
) -> None:
    user_config.write(driver_section.format(dir=driver_config.dir) + TWO_PROFILES, driver_section=False)
    (driver_config.dir / "empty").mkdir()
    if "/empty" in driver_section:  # the driver harness runs on that (empty) folder
        hub.env["OPENCODE_CONFIG_DIR"] = str(driver_config.dir / "empty")
    err = hub.refused().stderr
    assert "refusing to start" in err and expected in err, err


@pytest.mark.parametrize(
    ("env", "expected"),
    [
        (
            {"OPENCODE_CONFIG_DIR": None},
            "OPENCODE_CONFIG_DIR is unset: the hub must be started by the driver",
        ),
        ({"OPENCODE_CONFIG_DIR": "/home/someone/.config/opencode"}, "not the driver config"),
        ({"OPENCODE_CONFIG": "/tmp/extra.json"}, "OPENCODE_CONFIG is set: it merges another config"),
        ({"OPENCODE_CONFIG_CONTENT": "{}"}, "OPENCODE_CONFIG_CONTENT is set"),
    ],
)
def test_the_hub_refuses_unless_the_driver_harness_runs_on_the_dedicated_config(
    hub: HubLaunch, user_config: UserConfig, env: dict[str, str | None], expected: str
) -> None:
    """OpenCode passes its environment to the MCP servers it starts (checked with OpenCode 2.4.2)."""
    user_config.write(TWO_PROFILES)
    hub.env.update(env)
    err = hub.refused().stderr
    assert "refusing to start" in err and expected in err, err


def test_a_command_in_the_json_config_on_a_cloud_model_is_refused(
    hub: HubLaunch, user_config: UserConfig, driver_config: DriverConfig
) -> None:
    user_config.write(TWO_PROFILES)
    driver_config.write(changed(command={"review": {"template": "x", "model": "openrouter/big-model"}}))
    assert "command.review.model: 'openrouter/big-model'" in hub.refused().stderr
