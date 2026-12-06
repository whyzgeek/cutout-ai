"""M3 ticket 06: `cutout undo` from the command line, and undo across hub restarts."""

from __future__ import annotations

import subprocess
import sys
from typing import Any

from harness import FakeDelegate, HubLaunch, UserConfig, driver
from test_delegation import delegate, setup, wait_done

SCOPE = {"write": ["src/billing/"]}
INVOICE = "src/billing/invoice.py"


def cutout(hub: HubLaunch, *args: str) -> subprocess.CompletedProcess[str]:
    argv = [sys.executable, "-m", "cutout", *args]
    return subprocess.run(
        argv, capture_output=True, text=True, timeout=120, env=hub.environ(), cwd=hub.project.root
    )


def writes(content: str) -> list[dict[str, Any]]:
    return [
        {"call": "write", "args": {"filePath": INVOICE, "content": content}},
        {"call": "write", "args": {"filePath": "src/billing/new.py", "content": "x = 1\n"}},
    ]


async def test_undo_works_after_the_hub_restarts(
    hub: HubLaunch, user_config: UserConfig, fake: FakeDelegate
) -> None:
    before = (hub.project.root / INVOICE).read_text()
    setup(user_config, fake, writes("changed\n"))
    async with driver(hub) as d:
        did = await delegate(d, scope=SCOPE)
        await wait_done(d, [did])
    async with driver(hub) as d:  # a new hub
        result = await d.call("undo", id=did)
    assert result["undone"] == did
    assert (hub.project.root / INVOICE).read_text() == before
    assert not (hub.project.root / "src/billing/new.py").exists()


async def test_ids_go_on_across_restarts(hub: HubLaunch, user_config: UserConfig, fake: FakeDelegate) -> None:
    setup(user_config, fake, [{"say": "one"}], [{"say": "two"}])
    async with driver(hub) as d:
        first = await delegate(d, scope=SCOPE)
        await wait_done(d, [first])
    async with driver(hub) as d:
        second = await delegate(d, scope=SCOPE)
        await wait_done(d, [second])
    assert first != second


async def test_cutout_undo_lists_and_undoes(
    hub: HubLaunch, user_config: UserConfig, fake: FakeDelegate
) -> None:
    before = (hub.project.root / INVOICE).read_text()
    setup(user_config, fake, writes("changed\n"))
    async with driver(hub) as d:
        did = await delegate(d, scope=SCOPE)
        await wait_done(d, [did])
    listed = cutout(hub, "undo")
    assert listed.returncode == 0 and did in listed.stdout and "src/billing" in listed.stdout
    (hub.project.root / INVOICE).write_text("edited by the user\n")
    kept = cutout(hub, "undo", did)
    assert kept.returncode == 1 and INVOICE in kept.stderr  # changed since: not without --force
    assert (hub.project.root / INVOICE).read_text() == "edited by the user\n"
    done = cutout(hub, "undo", did, "--force")
    assert done.returncode == 0, done.stderr
    assert (hub.project.root / INVOICE).read_text() == before
    assert not (hub.project.root / "src/billing/new.py").exists()
    again = cutout(hub, "undo", did)
    assert again.returncode == 1 and "already undone" in again.stderr


async def test_cutout_undo_refuses_while_a_hub_runs_here(
    hub: HubLaunch, user_config: UserConfig, fake: FakeDelegate
) -> None:
    setup(user_config, fake, writes("changed\n"))
    async with driver(hub) as d:
        did = await delegate(d, scope=SCOPE)
        await wait_done(d, [did])
        refused = cutout(hub, "undo", did)
    assert refused.returncode == 1 and "a hub is running" in refused.stderr
