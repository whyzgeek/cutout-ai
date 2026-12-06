"""Ticket 10: mapping back, in execution arguments and with `restore` (R5.10, R7.3, R3.11)."""

from __future__ import annotations

import hashlib
from typing import Any

from harness import TWO_PROFILES, FakeDelegate, HubLaunch, UserConfig, crossings, driver
from test_delegation import AUTO, delegate, wait_done

KEY = "sk-cutout-canary-3f9a1c7e5b2d4086a1e9"
PLACEHOLDER = (
    "{{match:CUTOUT_SECRET_\\d+}}"  # the key's placeholder, from the settings file the delegate read
)
SCOPE = {"write": ["src/"], "read": ["config/"], "commands": ["python3 *", "echo *"]}


def call(tool: str, **args: Any) -> dict[str, Any]:
    return {"call": tool, "args": args}


def setup(user_config: UserConfig, fake: FakeDelegate, *turns: list[dict[str, Any]]) -> None:
    fake.script(*turns)
    user_config.write(TWO_PROFILES + fake.profile() + AUTO)


async def test_a_command_with_a_placeholder_runs_with_the_real_secret_which_never_crosses(
    hub: HubLaunch, user_config: UserConfig, fake: FakeDelegate
) -> None:
    digest = "import hashlib,sys; print(hashlib.sha256(sys.argv[1].encode()).hexdigest())"
    calls = [
        call("read", filePath="config/settings.toml"),
        call("bash", command=f'python3 -c "{digest}" "{PLACEHOLDER}"', description="use the key"),
        call("bash", command=f"echo {PLACEHOLDER}", description="print it"),
    ]
    setup(user_config, fake, calls)
    async with driver(hub) as d:
        await wait_done(d, [await delegate(d, scope=SCOPE)], sensitive="once")
    _, hashed, echoed = fake.calls()
    assert hashlib.sha256(KEY.encode()).hexdigest() in hashed["reply"]  # it ran with the real key
    assert "CUTOUT_SECRET_" in echoed["reply"]  # its output was rewritten before it crossed
    hub.project.assert_no_canary(fake.received())
    hub.project.assert_no_canary("\n".join(r["text"] for r in crossings(hub.project)))


async def test_a_file_the_delegate_writes_keeps_its_fakes_and_restore_puts_real_values_back(
    hub: HubLaunch, user_config: UserConfig, fake: FakeDelegate
) -> None:
    calls = [
        call("read", filePath="config/settings.toml"),
        call("write", filePath="src/letter.txt", content=f"Your key: {PLACEHOLDER}\n"),
    ]
    setup(user_config, fake, calls)
    letter = hub.project.root / "src/letter.txt"
    async with driver(hub) as d:
        await wait_done(d, [await delegate(d, scope=SCOPE)], sensitive="once")
        assert "CUTOUT_SECRET_" in letter.read_text() and KEY not in letter.read_text()
        result = await d.call("restore", path="src/letter.txt")
        assert result == {"restored": "src/letter.txt", "values": 1, "class": "sensitive"}
        assert letter.read_text() == f"Your key: {KEY}\n"
        summary = await d.call("assess", paths=["src/letter.txt"])
        assert summary["counts"]["sensitive"] == 1  # never `normal` again (R3.11)
        await d.review_map()
        fake.trace_path.unlink()
        fake.script([call("read", filePath="src/letter.txt")])  # the next delegate reads it
        await wait_done(d, [await delegate(d, scope=SCOPE)], sensitive="once")
    [again] = fake.calls()
    assert KEY not in again["reply"] and "CUTOUT_SECRET_" in again["reply"]
    [record] = [r for r in crossings(hub.project) if r["kind"] == "restore"]
    assert record["path"] == "src/letter.txt"
    hub.project.assert_no_canary(record["text"])


async def test_restore_refuses_cutout_files_and_paths_outside_the_project(
    hub: HubLaunch, user_config: UserConfig, fake: FakeDelegate
) -> None:
    setup(user_config, fake, [])
    hub.project.write_config("")
    async with driver(hub) as d:
        assert "Cutout's own" in await d.refusal("restore", path="cutout.toml")
        assert "outside the project" in await d.refusal("restore", path="../elsewhere.txt")
