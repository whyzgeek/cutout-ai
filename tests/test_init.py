"""M3 ticket 01: `cutout init` writes the dedicated driver config (architecture §5.4).

Run as a user would, against a temporary home: the user's everyday OpenCode config is a file in the test
folder, the driver config the fixture's folder. The last test asks the real OpenCode which providers it sees
(skipped without OpenCode).
"""

from __future__ import annotations

import hashlib
import json
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
from harness import OPENCODE, TWO_PROFILES, HubLaunch, UserConfig, driver

from cutout.driver_check import read_jsonc

EVERYDAY: dict[str, Any] = {
    "$schema": "https://opencode.ai/config.json",
    "model": "cloud/big",
    "providers": {
        "local": {
            "name": "my llama.cpp",
            "package": "@opencode/ai/providers/openai-compatible",
            "settings": {"baseURL": "http://127.0.0.1:18080/v1", "apiKey": "{env:LOCAL_MODEL_KEY}"},
            "models": {"coder": {"modelID": "some-local-model"}},
        },
        "cloud": {
            "name": "a cloud router",
            "package": "@opencode/ai/providers/openai-compatible",
            "settings": {"baseURL": "https://router.example/api/v1", "apiKey": "{env:ROUTER_KEY}"},
            "models": {"big": {"modelID": "vendor/big"}},
        },
    },
    "mcp": {"servers": {"search": {"type": "local", "command": ["search-server"]}}},
}


def everyday(tmp_path: Path, config: dict[str, Any] = EVERYDAY) -> Path:
    path = tmp_path / "everyday-opencode.json"
    path.write_text(json.dumps(config, indent=2))
    return path


def init(hub: HubLaunch, source: Path, *extra: str) -> subprocess.CompletedProcess[str]:
    argv = [sys.executable, "-m", "cutout", "init", "--from", str(source), *extra]
    return subprocess.run(
        argv, capture_output=True, text=True, timeout=120, env=hub.environ(), cwd=hub.project.root
    )


def fresh(user_config: UserConfig) -> Path:
    """The driver config folder, empty (the fixture writes a config there; init starts from nothing)."""
    for f in user_config.driver.dir.glob("*"):
        if f.is_file():
            f.unlink()
    user_config.write(TWO_PROFILES)
    return user_config.driver.dir / "opencode.json"


async def test_init_writes_a_local_only_driver_config_the_hub_accepts(
    hub: HubLaunch, user_config: UserConfig, tmp_path: Path
) -> None:
    target = fresh(user_config)
    source = everyday(tmp_path)
    before = hashlib.sha256(source.read_bytes()).hexdigest()
    ran = init(hub, source)
    assert ran.returncode == 0, ran.stderr
    config = read_jsonc(target)
    assert set(config["providers"]) == {"local"} and config["enabled_providers"] == ["local"]
    assert config["model"] == "local/coder"
    hub_server = config["mcp"]["servers"]["cutout"]
    assert hub_server["codemode"] is False and hub_server["command"][-1] == "hub"
    assert config["mcp"]["timeout"]["execution"] >= 3_600_000  # held calls (M0 check 4)
    asked = {p["action"] for p in config["permissions"] if p["effect"] == "ask"}
    assert {"cutout_approve", "cutout_undo", "cutout_restore", "cutout_run_offline"} <= asked
    assert (user_config.driver.dir / "plugins/cutout/index.ts").exists()
    assert (user_config.driver.dir / "skills/cutout/SKILL.md").exists()
    assert str(user_config.driver.dir / "skills") in config["skills"]
    assert hashlib.sha256(source.read_bytes()).hexdigest() == before  # the everyday config is untouched
    assert "search" not in config["mcp"]["servers"]  # the user's other servers aren't copied by default
    async with driver(hub) as d:  # the hub starts on it (its local-only check passes)
        assert (await d.call("profiles"))["profiles"]


def test_running_init_again_keeps_what_the_user_added(
    hub: HubLaunch, user_config: UserConfig, tmp_path: Path
) -> None:
    target = fresh(user_config)
    source = everyday(tmp_path)
    assert init(hub, source).returncode == 0
    config = read_jsonc(target)
    config["theme"] = "mine"
    config["permissions"].append({"action": "bash", "resource": "*", "effect": "ask"})
    target.write_text(json.dumps(config))
    assert init(hub, source).returncode == 0
    again = read_jsonc(target)
    assert again["theme"] == "mine"
    assert {"action": "bash", "resource": "*", "effect": "ask"} in again["permissions"]
    approve = [p for p in again["permissions"] if p["action"] == "cutout_approve"]
    assert len(approve) == 1 and again["skills"].count(str(user_config.driver.dir / "skills")) == 1


def test_a_cloud_provider_named_as_local_is_refused(
    hub: HubLaunch, user_config: UserConfig, tmp_path: Path
) -> None:
    fresh(user_config)
    user_config.write(
        f'[driver]\nconfig_dir = "{user_config.driver.dir}"\nlocal_providers = ["local", "cloud"]\n\n'
        + TWO_PROFILES,
        driver_section=False,
    )
    ran = init(hub, everyday(tmp_path))
    assert ran.returncode == 2 and "cloud" in ran.stderr and "router.example" in ran.stderr
    assert not (user_config.driver.dir / "opencode.json").exists()


def test_a_key_written_out_is_refused(hub: HubLaunch, user_config: UserConfig, tmp_path: Path) -> None:
    """The driver config gets keys by `{env:...}` reference only, never a copy of the value."""
    fresh(user_config)
    mine = json.loads(json.dumps(EVERYDAY))
    mine["providers"]["local"]["settings"]["apiKey"] = "sk-local-canary-5d1e"
    ran = init(hub, everyday(tmp_path, mine))
    assert ran.returncode == 2 and "apiKey" in ran.stderr and "{env:" in ran.stderr
    assert "sk-local-canary-5d1e" not in ran.stdout + ran.stderr
    assert not (user_config.driver.dir / "opencode.json").exists()


def test_a_missing_driver_section_says_what_to_add(
    hub: HubLaunch, user_config: UserConfig, tmp_path: Path
) -> None:
    user_config.write(TWO_PROFILES, driver_section=False)
    ran = init(hub, everyday(tmp_path))
    assert ran.returncode == 2 and "[driver]" in ran.stderr and "local_providers" in ran.stderr


@pytest.mark.skipif(not OPENCODE.exists(), reason="needs OpenCode")
def test_opencode_on_the_driver_config_sees_only_the_local_provider(
    hub: HubLaunch, user_config: UserConfig, tmp_path: Path
) -> None:
    fresh(user_config)
    assert init(hub, everyday(tmp_path)).returncode == 0
    home = tmp_path / "oc-home"
    env = {
        "PATH": "/usr/bin:/bin", "HOME": str(home), "XDG_CONFIG_HOME": str(home / "config"),
        "XDG_DATA_HOME": str(home / "data"), "XDG_STATE_HOME": str(home / "state"),
        "XDG_CACHE_HOME": str(home / "cache"), "OPENCODE_CONFIG_DIR": str(user_config.driver.dir),
    }  # fmt: skip
    listed = subprocess.run([str(OPENCODE), "models", "--standalone"], capture_output=True, text=True,
                            timeout=120, env=env, cwd=hub.project.root)  # fmt: skip
    models = [line for line in listed.stdout.splitlines() if "/" in line]
    assert models and all(m.startswith("local/") for m in models), listed.stdout + listed.stderr


@pytest.mark.skipif(not OPENCODE.exists(), reason="needs OpenCode")
@pytest.mark.timeout(180)
def test_opencode_on_the_driver_config_runs_the_cutout_agent_whose_role_is_to_drive_and_delegate(
    hub: HubLaunch, user_config: UserConfig, tmp_path: Path
) -> None:
    fresh(user_config)
    assert init(hub, everyday(tmp_path)).returncode == 0
    assert read_jsonc(user_config.driver.dir / "opencode.json")["default_agent"] == "cutout"
    home = tmp_path / "oc-home"
    env = {
        "PATH": "/usr/bin:/bin", "HOME": str(home), "XDG_CONFIG_HOME": str(home / "config"),
        "XDG_DATA_HOME": str(home / "data"), "XDG_STATE_HOME": str(home / "state"),
        "XDG_CACHE_HOME": str(home / "cache"), "OPENCODE_CONFIG_DIR": str(user_config.driver.dir),
    }  # fmt: skip
    argv = [str(OPENCODE), "debug", "agents", "--standalone"]
    listed = subprocess.run(argv, capture_output=True, text=True, timeout=120, env=env, cwd=hub.project.root)
    agents = {a["id"]: a for a in json.loads(listed.stdout)}
    role = agents["cutout"]["system"]  # OpenCode's own opening is replaced by it
    assert agents["cutout"]["mode"] == "primary"
    assert "You are the driver" in role and "not the one who does the work" in role
    assert "cutout_delegate" in role and "`local`" in role


def test_init_says_how_to_get_the_spacy_model_when_it_is_missing(
    hub: HubLaunch, user_config: UserConfig, tmp_path: Path
) -> None:
    fresh(user_config)
    user_config.write(TWO_PROFILES + '\n[detectors]\nspacy_model = "xx_no_such_model"\n')
    ran = init(hub, everyday(tmp_path))  # not a terminal: it says what to run instead of asking
    assert ran.returncode == 0, ran.stderr
    assert "python -m spacy download xx_no_such_model" in ran.stdout
