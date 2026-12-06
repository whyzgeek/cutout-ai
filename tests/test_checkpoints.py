"""Ticket 12: checkpoints, undo, cancel and parallel delegates (R6.1, R6.7)."""

from __future__ import annotations

import os
import subprocess
import time
from pathlib import Path
from typing import Any

import pytest
from harness import TWO_PROFILES, FakeDelegate, HubLaunch, UserConfig, driver
from test_delegation import AUTO, delegate, wait_done

WRITE_SCOPE = {"write": ["src/billing/", "notes/"], "read": ["README.md"]}


def git(root: Path, *args: str) -> str:
    result = subprocess.run(["git", *args], cwd=root, capture_output=True, text=True, timeout=60, check=True)
    return result.stdout


def make_repo(root: Path) -> None:
    git(root, "init", "-q", "-b", "main")
    git(root, "-c", "user.name=t", "-c", "user.email=t@example.invalid", "add", "-A")
    git(root, "-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-q", "-m", "start")
    (root / "src/billing/invoice.py").write_text("# uncommitted edit by the user\n")  # a dirty tree
    (root / "notes").mkdir()
    (root / "notes/todo.txt").write_text("untracked\n")


def snapshot(root: Path) -> dict[str, Any]:
    """Every file and symlink outside `.git` and `.cutout`: content, exact mode, or link target."""
    found: dict[str, Any] = {}
    for p in root.rglob("*"):
        if {".git", ".cutout"} & set(p.relative_to(root).parts):
            continue
        if p.is_symlink():
            found[str(p.relative_to(root))] = ("link", os.readlink(p))
        elif p.is_file():
            found[str(p.relative_to(root))] = (oct(p.stat().st_mode & 0o7777), p.read_bytes())
    return found


def setup(user_config: UserConfig, fake: FakeDelegate, *turns: list[dict[str, Any]]) -> None:
    fake.script(*turns)
    user_config.write(TWO_PROFILES + fake.profile() + AUTO)


EDITS = [
    {"call": "write", "args": {"filePath": "src/billing/run.sh", "content": "#!/bin/sh\nexit 1\n"}},
    {"call": "write", "args": {"filePath": "src/billing/invoice.py", "content": "BROKEN\n"}},
    {"call": "write", "args": {"filePath": "src/billing/new.py", "content": "NEW\n"}},
    {"call": "write", "args": {"filePath": "notes/todo.txt", "content": "changed\n"}},
]


@pytest.mark.parametrize("in_git", [True, False])
async def test_undo_restores_the_write_scope_exactly(
    hub: HubLaunch, user_config: UserConfig, fake: FakeDelegate, in_git: bool
) -> None:
    root = hub.project.root
    (root / "src/billing/run.sh").write_text("#!/bin/sh\n")
    (root / "src/billing/run.sh").chmod(0o755)
    (root / "src/billing/shared").symlink_to(root / "tests", target_is_directory=True)
    if in_git:
        make_repo(root)
        before_git = (git(root, "status", "--porcelain"), git(root, "rev-parse", "HEAD"), git(root, "branch"))
    else:
        (root / "notes").mkdir()
        (root / "notes/todo.txt").write_text("untracked\n")
    setup(user_config, fake, EDITS)
    async with driver(hub) as d:
        await d.review_map()
        before = snapshot(root)
        did = await delegate(d, scope=WRITE_SCOPE)
        await wait_done(d, [did])
        assert (root / "src/billing/new.py").exists()
        result = await d.call("undo", id=did)
    assert result["undone"] == did
    assert snapshot(root) == before
    if in_git:
        assert (
            git(root, "status", "--porcelain"),
            git(root, "rev-parse", "HEAD"),
            git(root, "branch"),
        ) == before_git
        assert ".cutout" not in git(
            root, "status", "--porcelain", "--ignored=no"
        )  # git ignores Cutout's state
        assert git(root, "diff", "--cached") == ""  # the user's index is untouched


async def test_cancel_stops_the_delegate_and_its_held_calls(
    hub: HubLaunch, user_config: UserConfig, fake: FakeDelegate
) -> None:
    setup(user_config, fake, [{"call": "read", "args": {"filePath": "data/customers.csv"}}, {"sleep": 60}])
    async with driver(hub) as d:
        did = await delegate(d, scope=WRITE_SCOPE)
        for _ in range(20):
            events = (await d.call("wait", ids=[did], timeout=1))["events"]
            if events:
                break
        [request] = events
        t0 = time.monotonic()
        assert await d.call("cancel", id=did) == {"cancelled": did}
        result = await d.call("wait", ids=[did], timeout=20)
        assert [e["type"] for e in result["events"]] == ["cancelled"] and result["running"] == []
        assert time.monotonic() - t0 < 15
        error = await d.refusal("approve", request_id=request["request"], choice="once", text=request["text"])
        assert "no pending request" in error


async def test_overlapping_write_scopes_run_one_after_the_other_and_disjoint_ones_together(
    hub: HubLaunch, user_config: UserConfig, fake: FakeDelegate
) -> None:
    setup(user_config, fake, [{"sleep": 2}])
    async with driver(hub) as d:
        a = await delegate(d, scope={"write": ["src/"]})
        b = await delegate(d, scope={"write": ["src/billing/"]})  # inside a's: waits
        c = await delegate(d, scope={"write": ["notes/"]})  # disjoint: runs now
        queued = await d.call("wait", ids=[b], timeout=0)
        assert queued["running"] == [b]
        await wait_done(d, [a, b, c])
    started = sorted(r["t"] for r in fake.trace() if "prompt" in r)
    first, second, third = started
    assert second - first < 1.5  # a and c together
    assert third - first >= 2  # b after a finished


async def test_secret_and_ignored_files_never_go_into_git_objects(
    hub: HubLaunch, user_config: UserConfig, fake: FakeDelegate
) -> None:
    root = hub.project.root
    make_repo(root)
    (root / ".gitignore").write_text("notes/build/\n")
    (root / "notes/build").mkdir(parents=True)
    (root / "notes/build/out.txt").write_text("IGNORED-CANARY-77\n")
    (root / "notes/.env").write_text("TOKEN=SECRET-CANARY-91\n")
    setup(user_config, fake, EDITS)
    async with driver(hub) as d:
        await d.review_map()
        before = snapshot(root)
        did = await delegate(d, scope=WRITE_SCOPE)
        await wait_done(d, [did])
        await d.call("undo", id=did)
    assert snapshot(root) == before
    objects = subprocess.run(
        ["git", "cat-file", "--batch-all-objects", "--batch"],
        cwd=root,
        capture_output=True,
        timeout=60,
        check=True,
    ).stdout
    assert b"IGNORED-CANARY-77" not in objects and b"SECRET-CANARY-91" not in objects


async def test_an_approved_write_outside_the_write_scope_is_undone_too(
    hub: HubLaunch, user_config: UserConfig, fake: FakeDelegate
) -> None:
    root = hub.project.root
    setup(user_config, fake, [{"call": "write", "args": {"filePath": "README.md", "content": "changed\n"}}])
    async with driver(hub) as d:
        await d.review_map()
        before = snapshot(root)
        did = await delegate(d, scope=WRITE_SCOPE)
        for _ in range(20):
            events = (await d.call("wait", ids=[did], timeout=1))["events"]
            if events:
                break
        [request] = events
        await d.call("approve", request_id=request["request"], choice="once", text=request["text"])
        await wait_done(d, [did])
        assert (root / "README.md").read_text() == "changed\n"
        await d.call("undo", id=did)
    assert snapshot(root) == before


async def test_undo_keeps_later_work_unless_forced(
    hub: HubLaunch, user_config: UserConfig, fake: FakeDelegate
) -> None:
    root = hub.project.root
    setup(user_config, fake, EDITS[:2])
    async with driver(hub) as d:
        first = await delegate(d, scope=WRITE_SCOPE)
        await wait_done(d, [first])
        second = await delegate(d, scope={"write": ["src/billing/"]})
        await wait_done(d, [second])
        assert f"{second} changed the same place later" in await d.refusal("undo", id=first)
        await d.call("undo", id=second)
        (root / "src/billing/invoice.py").write_text("# the user's own edit after the delegation\n")
        error = await d.refusal("undo", id=first)
        assert "changed since" in error and "src/billing/invoice.py" in error
        await d.call("undo", id=first, force=True)
    assert not (root / "src/billing/new.py").exists()


async def test_writes_outside_the_project_are_refused(
    hub: HubLaunch, user_config: UserConfig, fake: FakeDelegate
) -> None:
    setup(user_config, fake, [{"call": "write", "args": {"filePath": "../elsewhere.txt", "content": "x"}}])
    async with driver(hub) as d:
        await wait_done(d, [await delegate(d, scope=WRITE_SCOPE)])
    [call] = fake.calls()
    assert call["is_error"] and "outside the project" in call["reply"]
    assert not (hub.project.root.parent / "elsewhere.txt").exists()
