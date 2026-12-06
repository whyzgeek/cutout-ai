"""M3 ticket 07: the driver skill. It names every tool the hub offers, and the real OpenCode on the driver
config offers it to the model (skipped without OpenCode)."""

from __future__ import annotations

import json
import socket
import subprocess
import time
import urllib.request
from base64 import b64encode
from pathlib import Path

import pytest
from harness import OPENCODE, TWO_PROFILES, HubLaunch, UserConfig, driver
from test_init import everyday, fresh, init

SKILL = Path(__file__).parents[1] / "src" / "cutout" / "prompts" / "driver-skill.md"


async def test_the_skill_names_every_tool_the_hub_offers(hub: HubLaunch, user_config: UserConfig) -> None:
    user_config.write(TWO_PROFILES)
    async with driver(hub) as d:
        listed = await d.session.list_tools()
    text = SKILL.read_text()
    missing = [t.name for t in listed.tools if f"cutout_{t.name}" not in text]
    assert not missing, missing


async def test_the_hubs_own_instructions_carry_the_preference_when_the_skill_is_not_loaded(
    hub: HubLaunch, user_config: UserConfig
) -> None:
    user_config.write(TWO_PROFILES)
    async with driver(hub) as d:
        said = " ".join(d.instructions.split())  # the file's line breaks don't matter
    assert "cutout skill" in said and "preference: speed" in said
    assert "You are the driver" in said and "you don't do the work yourself" in said
    assert "not a request to keep the work local" in said
    assert "invented stand-in" in said and "left out" in said and "anonymised" in said


async def test_the_hubs_instructions_name_this_projects_preference_so_the_driver_needs_no_call_to_learn_it(
    hub: HubLaunch, user_config: UserConfig
) -> None:
    user_config.write(TWO_PROFILES)
    async with driver(hub) as d:
        assert "This project's preference: speed" in d.instructions
    user_config.write(TWO_PROFILES + '\n[project]\nprefer = "cloud"\n')
    async with driver(hub) as d:
        assert "This project's preference: cloud" in d.instructions


def test_the_skill_explains_every_preference_the_user_can_set() -> None:
    from typing import get_args

    from cutout.config import Prefer

    text = SKILL.read_text()
    missing = [value for value in get_args(Prefer) if f"`{value}`" not in text]
    assert "`prefer`" in text and not missing, missing


@pytest.mark.skipif(not OPENCODE.exists(), reason="needs OpenCode")
@pytest.mark.timeout(180)
def test_opencode_offers_the_skill_on_the_driver_config(
    hub: HubLaunch, user_config: UserConfig, tmp_path: Path
) -> None:
    fresh(user_config)
    assert init(hub, everyday(tmp_path)).returncode == 0
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    home = tmp_path / "oc-home"
    env = {
        "PATH": "/usr/bin:/bin", "HOME": str(home), "XDG_CONFIG_HOME": str(home / "config"),
        "XDG_DATA_HOME": str(home / "data"), "XDG_STATE_HOME": str(home / "state"),
        "XDG_CACHE_HOME": str(home / "cache"), "OPENCODE_CONFIG_DIR": str(user_config.driver.dir),
        "OPENCODE_SERVER_PASSWORD": "pw",
    }  # fmt: skip
    argv = [str(OPENCODE), "serve", "--hostname", "127.0.0.1", "--port", str(port)]
    server = subprocess.Popen(
        argv, env=env, cwd=hub.project.root, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
    )
    auth = "Basic " + b64encode(b"opencode:pw").decode()
    found: list[dict[str, str]] = []
    try:
        deadline = time.monotonic() + 90
        while time.monotonic() < deadline and not found:  # skills are discovered in the background
            try:
                req = urllib.request.Request(
                    f"http://127.0.0.1:{port}/api/skill?directory={hub.project.root}"
                )
                req.add_header("Authorization", auth)
                with urllib.request.urlopen(req, timeout=10) as r:
                    found = [s for s in json.loads(r.read())["data"] if s["id"] == "cutout"]
            except OSError:
                pass
            time.sleep(1)
    finally:
        server.terminate()
        server.wait(timeout=20)
    assert found and "cloud" in found[0]["description"]


def test_the_driver_role_says_every_example_in_a_brief_is_invented() -> None:
    """The evaluation (docs/12): a driver took the examples in its briefs from the real data."""
    role = " ".join((SKILL.parent / "driver-role.md").read_text().split())
    assert "Invent every example you give" in role and "never taken from the real data" in role
    assert "not even as an example of a format" in role
