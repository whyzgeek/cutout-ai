"""M3 ticket 02: the `cutout` launcher. It checks the hub starts and lists its tools, then runs OpenCode on
the driver config with its own data folder. Tested with the real OpenCode on a scripted fake model (skipped
without OpenCode); the refusals need no OpenCode.
"""

from __future__ import annotations

import json
import socket
import subprocess
import sys
from pathlib import Path

import pytest
from harness import OPENCODE, HubLaunch, UserConfig
from test_init import EVERYDAY, everyday, fresh, init

FAKE_LLM = Path(__file__).with_name("fake_llm.py")


def cutout(hub: HubLaunch, home: Path, *args: str, timeout: float = 120) -> subprocess.CompletedProcess[str]:
    env = {
        **hub.environ(), "HOME": str(home), "PATH": f"{OPENCODE.parent}:/usr/bin:/bin",
        "XDG_DATA_HOME": str(home / "data"), "XDG_STATE_HOME": str(home / "state"),
        "XDG_CACHE_HOME": str(home / "cache"),
    }  # fmt: skip
    env.pop("OPENCODE_CONFIG_DIR")  # the launcher sets it
    argv = [sys.executable, "-m", "cutout", *args]
    return subprocess.run(
        argv, capture_output=True, text=True, timeout=timeout, env=env, cwd=hub.project.root
    )


def test_the_launcher_refuses_when_the_hub_cannot_start(
    hub: HubLaunch, user_config: UserConfig, tmp_path: Path
) -> None:
    fresh(user_config)  # no driver config written yet
    ran = cutout(hub, tmp_path / "home", "--version")
    assert ran.returncode != 0 and "cutout init" in ran.stderr


def test_the_launcher_refuses_a_cloud_model_in_the_driver_config(
    hub: HubLaunch, user_config: UserConfig, tmp_path: Path
) -> None:
    fresh(user_config)
    assert init(hub, everyday(tmp_path)).returncode == 0
    config = json.loads((user_config.driver.dir / "opencode.json").read_text())
    config["agents"] = {"helper": {"model": "cloud/big"}}
    (user_config.driver.dir / "opencode.json").write_text(json.dumps(config))
    ran = cutout(hub, tmp_path / "home", "--version")
    assert ran.returncode != 0 and "cloud/big" in ran.stderr


@pytest.mark.skipif(not OPENCODE.exists(), reason="needs OpenCode")
@pytest.mark.timeout(300)
def test_the_launcher_runs_opencode_with_the_hub(
    hub: HubLaunch, user_config: UserConfig, tmp_path: Path
) -> None:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    script = tmp_path / "script.json"
    script.write_text(json.dumps([{"tool": "cutout_profiles", "args": {}}, {"text": "done"}]))
    llm_log = tmp_path / "llm.jsonl"
    llm = subprocess.Popen([sys.executable, "-I", str(FAKE_LLM), str(port), str(script), str(llm_log)])
    try:
        fresh(user_config)
        mine = json.loads(json.dumps(EVERYDAY))
        mine["providers"]["local"]["settings"]["baseURL"] = f"http://127.0.0.1:{port}/v1"
        assert init(hub, everyday(tmp_path, mine)).returncode == 0
        ran = cutout(
            hub,
            tmp_path / "home",
            "run",
            "--standalone",
            "--format",
            "json",
            "list the profiles",
            timeout=240,
        )
    finally:
        llm.terminate()
        llm.wait(timeout=10)
    assert ran.returncode == 0, ran.stderr[-2000:]
    log = llm_log.read_text()
    assert "budget_left" in log and "frontier" in log  # the model saw the hub's answer (`profiles`)
    assert (tmp_path / "home" / "data" / "cutout" / "opencode").exists()  # OpenCode's own data folder
