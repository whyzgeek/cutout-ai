"""Ticket 17: cloud-built tools run offline on private data (R2.10)."""

from __future__ import annotations

import http.server
import threading
from collections.abc import Iterator
from pathlib import Path

import pytest
from harness import TWO_PROFILES, Driver, HubLaunch, UserConfig, driver, plant_project

TOOL = """import sys, urllib.request
if sys.argv[1] == "net":
    urllib.request.urlopen(sys.argv[2], timeout=5)
    print("CONNECTED")
else:
    for path in sys.argv[1:]:
        print(open(path).read().splitlines()[0])
"""


@pytest.fixture
def shared_home(tmp_path: Path, hub: HubLaunch) -> Path:
    home = tmp_path / "xdg-data"
    hub.env["XDG_DATA_HOME"] = str(home)
    return home


@pytest.fixture
def local_service() -> Iterator[str]:
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), http.server.SimpleHTTPRequestHandler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_address[1]}/"
    server.shutdown()


async def ready(hub: HubLaunch, user_config: UserConfig, d: Driver) -> None:
    await d.review_map()


def plant_tool(hub: HubLaunch) -> None:
    (hub.project.root / "src/tools").mkdir(parents=True)
    (hub.project.root / "src/tools/firstline.py").write_text(TOOL)


async def test_the_tool_has_no_network_even_when_it_tries(
    hub: HubLaunch, user_config: UserConfig, local_service: str, shared_home: Path
) -> None:
    plant_tool(hub)
    user_config.write(TWO_PROFILES)
    async with driver(hub) as d:
        result = await d.call(
            "run_offline", tool="src/tools/firstline.py", args=["net", local_service], read=[]
        )
    assert "CONNECTED" not in result["output"] and result["exit_code"] != 0


async def test_it_reads_only_the_paths_given(
    hub: HubLaunch, user_config: UserConfig, shared_home: Path
) -> None:
    plant_tool(hub)
    user_config.write(TWO_PROFILES)
    root = hub.project.root
    async with driver(hub) as d:
        ok = await d.call(
            "run_offline",
            tool="src/tools/firstline.py",
            args=[str(root / "data/customers.csv")],
            read=["data/customers.csv"],
        )
        assert ok["output"].startswith("name,email,phone") and ok["exit_code"] == 0  # private data, locally
        hidden = await d.call(
            "run_offline",
            tool="src/tools/firstline.py",
            args=[str(root / "README.md")],
            read=["data/customers.csv"],
        )
        assert "No such file" in hidden["output"] and hidden["exit_code"] != 0
        assert "secret" in await d.refusal(
            "run_offline", tool="src/tools/firstline.py", args=[], read=[".env"]
        )


async def test_tools_are_kept_per_project(hub: HubLaunch, user_config: UserConfig, shared_home: Path) -> None:
    plant_tool(hub)
    user_config.write(TWO_PROFILES)
    async with driver(hub) as d:
        first = await d.call(
            "run_offline", tool="src/tools/firstline.py", args=["README.md"], read=["README.md"]
        )
        assert first["tool"] == "firstline"
        (hub.project.root / "src/tools/firstline.py").unlink()  # kept even when the project's copy goes
        again = await d.call("run_offline", tool="firstline", args=["README.md"], read=["README.md"])
    assert again["output"].startswith("# Billing service")


async def test_sharing_a_tool_with_all_projects_takes_the_user_after_its_scan(
    hub: HubLaunch, user_config: UserConfig, shared_home: Path, tmp_path: Path
) -> None:
    plant_tool(hub)
    user_config.write(TWO_PROFILES)
    other_root = tmp_path / "other-project"
    other_root.mkdir()
    other = HubLaunch(plant_project(other_root), user_config, dict(hub.env))
    async with driver(hub) as d:
        await d.call("run_offline", tool="src/tools/firstline.py", args=["README.md"], read=["README.md"])
        request = await d.call("share_tool", tool="firstline")
        assert "network call (urllib.request.urlopen)" in request["text"]  # the scan, for the user to judge
        async with driver(other) as o:
            assert "no tool" in await o.refusal("run_offline", tool="firstline", args=[], read=[])
        await d.call("approve", request_id=request["request"], choice="once", text=request["text"])
    async with driver(other) as o:
        shared = await o.call("run_offline", tool="firstline", args=["README.md"], read=["README.md"])
    assert shared["output"].startswith("# Billing service")
