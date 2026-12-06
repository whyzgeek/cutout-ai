"""M2 ticket 03: one image per harness, from the repo's Dockerfiles, pinned, built locally, non-root.

Building needs Docker and the internet (npm), and takes minutes the first time; later runs reuse the image.
"""

from __future__ import annotations

import json
import subprocess
import sys

import pytest
from harness import HubLaunch, UserConfig, docker, internet

HARNESSES = {"claude-code": ("claude-agent-acp", "--version"), "opencode": ("opencode", "--version")}


def cutout(hub: HubLaunch, *args: str, timeout: float = 60) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "cutout", *args],
        capture_output=True,
        text=True,
        timeout=timeout,
        env=hub.environ(),
        cwd=hub.project.root,
    )


def test_cutout_images_lists_one_image_per_harness(
    hub: HubLaunch, user_config: UserConfig, docker_cmd: list[str]
) -> None:
    user_config.write(f"[delegates]\ndocker = {json.dumps(docker_cmd)}\n")
    listed = cutout(hub, "images")
    assert listed.returncode == 0, listed.stderr
    lines = listed.stdout.splitlines()
    for harness in HARNESSES:
        [line] = [line for line in lines if line.startswith(harness)]
        assert f"cutout-{harness}:" in line and ("built" in line or "missing" in line)


@pytest.mark.skipif(not internet(), reason="building needs the internet")
@pytest.mark.timeout(1800)
def test_the_images_build_and_run_offline_as_a_non_root_user(
    hub: HubLaunch, user_config: UserConfig, docker_cmd: list[str]
) -> None:
    user_config.write(f"[delegates]\ndocker = {json.dumps(docker_cmd)}\n")
    built = cutout(hub, "images", "build", timeout=1700)
    assert built.returncode == 0, built.stderr[-2000:]
    listed = cutout(hub, "images").stdout.splitlines()
    for harness, (binary, flag) in HARNESSES.items():
        [line] = [line for line in listed if line.startswith(harness)]
        assert "built" in line
        tag = line.split()[1]
        ran = docker(
            docker_cmd, "run", "--rm", "--network", "none", "--read-only", "--tmpfs", "/tmp",
            "--tmpfs", "/home/cutout:mode=1777", "-e", "HOME=/home/cutout", tag,
            "sh", "-c", f"id -u; test -f /opt/cutout/guest_bridge.py && echo bridge; {binary} {flag}",
            timeout=120,
        )  # fmt: skip
        assert ran.returncode == 0, ran.stderr
        uid, bridge, version = ran.stdout.split("\n")[:3]
        assert uid == "10001" and bridge == "bridge" and version.strip()
