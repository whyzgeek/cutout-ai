"""M2 ticket 08: `cutout selftest`, the isolation self-test (M2's exit criterion).

Offline: with the fake delegate's container profile (its harness turn is scripted). Real (`pytest -m real`):
both real harnesses, on the user's own credentials, as M2's exit criterion asks.
"""

from __future__ import annotations

import json
import subprocess
import sys

import pytest
from harness import TWO_PROFILES, FakeDelegate, HubLaunch, UserConfig, internet
from test_claude_code import TOKEN_FILE
from test_claude_code import profile as claude_profile
from test_opencode_cloud import openrouter_key
from test_opencode_cloud import profile as opencode_profile


def selftest(hub: HubLaunch, *profiles: str, timeout: float = 900) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "cutout", "selftest", *profiles],
        capture_output=True,
        text=True,
        timeout=timeout,
        env=hub.environ(),
        cwd=hub.project.root,
    )


@pytest.mark.skipif(not internet(), reason="the internet check needs the internet")
@pytest.mark.timeout(600)
def test_selftest_passes_for_an_isolated_profile(
    hub: HubLaunch, user_config: UserConfig, fake: FakeDelegate, docker_cmd: list[str], fake_image: str
) -> None:
    hub.env.update(FAKE_DELEGATE_KEY="key")
    fake.script([{"call": "ping", "args": {}}, {"say": "{{match:pong-[0-9a-f]+}}"}])
    user_config.write(
        TWO_PROFILES
        + fake.in_container(fake_image, hub.project)
        + f"\n[delegates]\ndocker = {json.dumps(docker_cmd)}\n"
    )
    ran = selftest(hub, "fake")
    lines = ran.stdout.splitlines()
    assert ran.returncode == 0, ran.stdout + ran.stderr
    for check in ("no network but the bridges", "host, LAN, bridge, metadata refused", "internet open",
                  "no host files or Docker socket", "credential by name",
                  "credential not on the command line",
                  "the injected MCP is reachable", "only the injected MCP", "own tools off",
                  "model check refuses another model", "harness answers",
                  "fails closed without Docker", "fails closed without the egress proxy"):  # fmt: skip
        assert any(line.startswith("PASS") and check in line for line in lines), (check, ran.stdout)
    assert "key" not in ran.stdout  # the credential's value is never shown


def test_selftest_fails_when_the_image_is_missing(
    hub: HubLaunch, user_config: UserConfig, fake: FakeDelegate, docker_cmd: list[str]
) -> None:
    hub.env.update(FAKE_DELEGATE_KEY="key")
    fake.script([{"say": "ok"}])
    user_config.write(
        TWO_PROFILES + fake.in_container("cutout-test-missing:none", hub.project)
        + f"\n[delegates]\ndocker = {json.dumps(docker_cmd)}\n"
    )  # fmt: skip
    ran = selftest(hub, "fake")
    assert ran.returncode == 1
    assert any(line.startswith("FAIL") and "isn't there" in line for line in ran.stdout.splitlines()), (
        ran.stdout
    )


@pytest.mark.real
@pytest.mark.timeout(1200)
def test_selftest_passes_for_both_real_harnesses(
    hub: HubLaunch, user_config: UserConfig, docker_cmd: list[str]
) -> None:
    key = openrouter_key()
    if not TOKEN_FILE.exists() or key is None or not internet():
        pytest.skip("needs the Claude token, an OpenRouter key and the internet")
    hub.env.update(CLAUDE_CODE_OAUTH_TOKEN=TOKEN_FILE.read_text().strip(), OPENROUTER_API_KEY=key)
    user_config.write(
        TWO_PROFILES + claude_profile() + opencode_profile("OPENROUTER_API_KEY")
        + f"\n[delegates]\ndocker = {json.dumps(docker_cmd)}\n"
    )  # fmt: skip
    ran = selftest(hub, "cc", "oc", timeout=1100)
    print("\n" + ran.stdout)
    assert ran.returncode == 0, ran.stdout + ran.stderr
