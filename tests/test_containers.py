"""M2 ticket 01: a delegate in a container, isolated, reached only over the MCP bridge.

The scripted fake delegate runs in a real Docker container (the test image), driven through the driver tools,
as in M1. Skipped without Docker.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from harness import TWO_PROFILES, FakeDelegate, HubLaunch, UserConfig, base_image, containers_of, driver
from test_delegation import AUTO, SCOPE, delegate, wait_done


def setup(
    user_config: UserConfig,
    fake: FakeDelegate,
    hub: HubLaunch,
    docker_cmd: list[str],
    image: str,
    *turns: list[dict[str, Any]],
    extra: str = "",
) -> None:
    fake.script(*turns)
    delegates = f"\n[delegates]\ndocker = {json.dumps(docker_cmd)}\n{extra}"
    user_config.write(TWO_PROFILES + fake.in_container(image, hub.project) + AUTO + delegates)


async def test_a_delegation_runs_end_to_end_in_a_container(
    hub: HubLaunch, user_config: UserConfig, fake: FakeDelegate, docker_cmd: list[str], fake_image: str
) -> None:
    setup(
        user_config,
        fake,
        hub,
        docker_cmd,
        fake_image,
        [
            {"call": "read", "args": {"filePath": "README.md"}},
            {"call": "write", "args": {"filePath": "src/billing/tax.py", "content": "RATE = 0.2\n"}},
        ],
    )
    async with driver(hub) as d:
        [done] = await wait_done(d, [await delegate(d)])
    assert done["type"] == "done"
    read, write = fake.calls()
    assert not read["is_error"] and read["reply"] == (hub.project.root / "README.md").read_text()
    assert not write["is_error"]
    assert (hub.project.root / "src/billing/tax.py").read_text() == "RATE = 0.2\n"
    assert containers_of(docker_cmd, hub.project) == []


async def test_inside_the_container_there_is_nothing_of_the_host(
    hub: HubLaunch, user_config: UserConfig, fake: FakeDelegate, docker_cmd: list[str], fake_image: str
) -> None:
    hub.env.update(FAKE_DELEGATE_KEY="key-for-the-delegate", OTHER_SECRET="AKIAZ7CUTOUTCANARY01")
    probe = {
        "paths": [str(hub.project.root), str(Path.home()), "/var/run/docker.sock"],
        "write": ["/", "/etc", "/usr", "/work", "/tmp"],
        "connect": ["1.1.1.1:53", "172.17.0.1:22", "127.0.0.1:22"],
        "resolve": ["example.com"],
    }
    setup(user_config, fake, hub, docker_cmd, fake_image, [{"probe": probe}])
    async with driver(hub) as d:
        await wait_done(d, [await delegate(d)])
    [start] = [r for r in fake.trace() if "servers" in r]
    [seen] = [r["probe"] for r in fake.trace() if "probe" in r]
    assert start["env"]["FAKE_DELEGATE_KEY"] == "key-for-the-delegate"
    assert "OTHER_SECRET" not in start["env"] and "XDG_CONFIG_HOME" not in start["env"]
    assert str(hub.project.root) not in json.dumps(start["env"])
    assert seen["paths"] == dict.fromkeys(probe["paths"], False)  # no project, no home, no Docker socket
    assert seen["write"] == {"/": False, "/etc": False, "/usr": False, "/work": True, "/tmp": True}
    assert seen["interfaces"] == ["lo"]  # no network interface besides loopback: no route out at all
    assert seen["connect"] == dict.fromkeys(probe["connect"], False)
    assert seen["resolve"] == {"example.com": False}  # not even DNS


async def test_the_bridge_is_the_only_way_out_and_needs_the_token(
    hub: HubLaunch, user_config: UserConfig, fake: FakeDelegate, docker_cmd: list[str], fake_image: str
) -> None:
    turns = [
        {"call": "read", "args": {"filePath": "README.md"}, "token": ""},
        {"call": "read", "args": {"filePath": "README.md"}, "token": "guessed"},
    ]
    setup(user_config, fake, hub, docker_cmd, fake_image, turns)
    async with driver(hub) as d:
        await wait_done(d, [await delegate(d)])
    assert [c["status"] for c in fake.calls()] == [401, 401]
    assert "Hello" not in fake.received()


async def test_the_container_is_removed_after_cancel_a_turn_timeout_and_the_hub_exit(
    hub: HubLaunch, user_config: UserConfig, fake: FakeDelegate, docker_cmd: list[str], fake_image: str
) -> None:
    setup(user_config, fake, hub, docker_cmd, fake_image, [{"sleep": 120}], extra="turn_timeout = 3\n")
    async with driver(hub) as d:
        timed_out = await delegate(d)  # the turn clock runs out
        assert (await wait_done(d, [timed_out], timeout=60))[0]["type"] in ("done", "failed")
        assert containers_of(docker_cmd, hub.project) == []
    setup(user_config, fake, hub, docker_cmd, fake_image, [{"sleep": 120}])
    async with driver(hub) as d:
        cancelled = await delegate(d)
        await d.call("wait", ids=[cancelled], timeout=5)
        assert containers_of(docker_cmd, hub.project) != []  # it's running
        await d.call("cancel", id=cancelled)
        events = (await d.call("wait", ids=[cancelled], timeout=60))["events"]
        assert [e["type"] for e in events] == ["cancelled"]
        assert containers_of(docker_cmd, hub.project) == []
        await delegate(d)  # still running when the hub exits
        await d.call("wait", ids=[], timeout=5)
    assert containers_of(docker_cmd, hub.project) == []


async def test_without_docker_or_the_image_nothing_is_delegated(
    hub: HubLaunch, user_config: UserConfig, fake: FakeDelegate, docker_cmd: list[str], fake_image: str
) -> None:
    for docker, image, expected in [
        (["/nonexistent/docker"], fake_image, "Docker isn't available"),
        (docker_cmd, "cutout-test-missing:none", "image 'cutout-test-missing:none' isn't there"),
    ]:
        setup(user_config, fake, hub, docker, image, [])
        async with driver(hub) as d:
            await d.review_map()
            base = {"task": "t", "profile": "fake", "brief": "b", "scope": SCOPE, "driver_model": "m"}
            assert expected in await d.refusal("delegate", **base)
    assert fake.trace() == []


def test_a_real_harness_cannot_run_without_a_container(hub: HubLaunch, user_config: UserConfig) -> None:
    user_config.write(
        '[profiles.cc]\nharness = "claude-code"\nmodel = "m"\ntier = "t"\nproviders = ["anthropic"]\n'
        'auth_env = "K"\nsubscription = true\nisolation = "none"\n'
    )
    refused = hub.refused()
    assert refused.returncode != 0 and 'isolation = "none"' in refused.stderr


async def test_an_image_without_the_guest_bridge_fails_closed(
    hub: HubLaunch, user_config: UserConfig, fake: FakeDelegate, docker_cmd: list[str]
) -> None:
    """The harness starts only once the bridges listen: an image without the bridge never runs it."""
    setup(user_config, fake, hub, docker_cmd, base_image(docker_cmd), [{"say": "hello"}])
    async with driver(hub) as d:
        [event] = await wait_done(d, [await delegate(d)], timeout=60)
    assert event["type"] == "failed"
    assert fake.trace() == []  # the harness never started: no brief, nothing crossed


async def test_a_consult_runs_in_a_container_with_no_tools(
    hub: HubLaunch, user_config: UserConfig, fake: FakeDelegate, docker_cmd: list[str], fake_image: str
) -> None:
    setup(user_config, fake, hub, docker_cmd, fake_image, [{"say": "Use a lookup table."}])
    async with driver(hub) as d:
        await d.review_map()
        answer = await d.call(
            "consult", task="t", profile="fake", question="How to map tax codes?", driver_model="m"
        )
    assert answer["answer"] == "Use a lookup table."
    [start] = [r for r in fake.trace() if "servers" in r]
    assert start["servers"] == [] and start["cwd"] == "/work"
    assert containers_of(docker_cmd, hub.project) == []


async def test_without_docker_nothing_is_consulted(
    hub: HubLaunch, user_config: UserConfig, fake: FakeDelegate, docker_cmd: list[str], fake_image: str
) -> None:
    setup(user_config, fake, hub, ["/nonexistent/docker"], fake_image, [{"say": "x"}])
    async with driver(hub) as d:
        await d.review_map()
        error = await d.refusal("consult", task="t", profile="fake", question="q", driver_model="m")
    assert "Docker isn't available" in error and fake.trace() == []
