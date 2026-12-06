"""M2 ticket 02: the egress proxy. A delegate's harness reaches the internet only through the hub's proxy, and
never the host, the LAN or loopback. Skipped without Docker; the allowed case also needs the internet."""

from __future__ import annotations

import pytest
from harness import FakeDelegate, HubLaunch, UserConfig, driver, internet, lan_address
from test_containers import setup
from test_delegation import delegate, wait_done


async def fetched(
    hub: HubLaunch,
    user_config: UserConfig,
    fake: FakeDelegate,
    docker: list[str],
    image: str,
    urls: list[str],
) -> tuple[dict[str, str], dict[str, str]]:
    setup(user_config, fake, hub, docker, image, [{"probe": {"fetch": urls}}])
    async with driver(hub) as d:
        await wait_done(d, [await delegate(d)])
    [start] = [r for r in fake.trace() if "servers" in r]
    [seen] = [r["probe"] for r in fake.trace() if "probe" in r]
    return start["env"], seen["fetch"]


async def test_the_host_the_lan_and_private_addresses_are_refused(
    hub: HubLaunch, user_config: UserConfig, fake: FakeDelegate, docker_cmd: list[str], fake_image: str
) -> None:
    refused = [
        "http://127.0.0.1:22/",  # the host's loopback (through the proxy, which runs on the host)
        "http://localhost:18080/v1/models",  # a local model server, by name
        "http://172.17.0.1/",  # the Docker bridge
        "https://10.0.0.1/",  # a private range, over HTTPS (CONNECT)
        "http://169.254.169.254/latest/meta-data/",  # link-local cloud metadata
        "http://[::1]:22/",  # IPv6 loopback
        "http://[::ffff:127.0.0.1]:22/",  # loopback inside IPv6
    ]
    if (lan := lan_address()) is not None:
        refused.append(f"http://{lan}:22/")  # the host's own LAN address
    env, seen = await fetched(hub, user_config, fake, docker_cmd, fake_image, refused)
    assert env["HTTPS_PROXY"].startswith("http://127.0.0.1:") and "127.0.0.1" in env["NO_PROXY"]
    assert {url: "403" in result for url, result in seen.items()} == dict.fromkeys(refused, True), seen
    log = (hub.project.root / ".cutout/log/egress.log").read_text()
    assert log.count(" DENY ") == len(refused)


async def test_malformed_targets_are_refused(
    hub: HubLaunch, user_config: UserConfig, fake: FakeDelegate, docker_cmd: list[str], fake_image: str
) -> None:
    bad = ["http://example.com:0/", "http://example.com:99999/", "https://example.com:4_43/"]
    _, seen = await fetched(hub, user_config, fake, docker_cmd, fake_image, bad)
    assert all("400" in result for result in seen.values()), seen


@pytest.mark.skipif(not internet(), reason="needs the internet")
async def test_the_internet_is_open(
    hub: HubLaunch, user_config: UserConfig, fake: FakeDelegate, docker_cmd: list[str], fake_image: str
) -> None:
    _, seen = await fetched(
        hub, user_config, fake, docker_cmd, fake_image, ["https://example.com/", "http://example.com/"]
    )
    assert seen == {"https://example.com/": "200", "http://example.com/": "200"}


async def test_a_consult_goes_through_the_proxy_too(
    hub: HubLaunch, user_config: UserConfig, fake: FakeDelegate, docker_cmd: list[str], fake_image: str
) -> None:
    """A consult has no proxied tools, but its harness's web tools use the same egress proxy."""
    refused = ["http://127.0.0.1:22/", "http://169.254.169.254/latest/meta-data/"]
    setup(user_config, fake, hub, docker_cmd, fake_image, [{"probe": {"fetch": refused}}, {"say": "ok"}])
    async with driver(hub) as d:
        await d.review_map()
        answer = await d.call("consult", task="t", profile="fake", question="q", driver_model="m")
    assert answer["answer"] == "ok"
    [seen] = [r["probe"] for r in fake.trace() if "probe" in r]
    assert all("403" in result for result in seen["fetch"].values()), seen
