"""Ticket 09: proxied commands in the bwrap sandbox (R2.8, R5.10; architecture §5.2)."""

from __future__ import annotations

import copy
import http.server
import os
import threading
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from harness import (
    LOCAL_DRIVER_CONFIG,
    TWO_PROFILES,
    DriverConfig,
    FakeDelegate,
    HubLaunch,
    UserConfig,
    driver,
)
from test_delegation import AUTO, delegate, wait_done

UNITTEST = (
    "import sys, unittest\nsys.path.insert(0, 'src')\nfrom billing.invoice import total\n"
    "class T(unittest.TestCase):\n    def test_total(self):\n"
    "        self.assertEqual(total([('a', 1.0), ('b', 2.5)]), 3.5)\n"
)


def bash(command: str, **extra: Any) -> dict[str, Any]:
    return {"call": "bash", "args": {"command": command, "description": "test", **extra}}


def setup(user_config: UserConfig, fake: FakeDelegate, calls: list[dict[str, Any]], extra: str = "") -> None:
    fake.script(calls)
    user_config.write(TWO_PROFILES + fake.profile() + AUTO + extra)


def replies(fake: FakeDelegate) -> list[str]:
    return [c["reply"] for c in fake.calls()]


SCOPE = {
    "write": ["src/", "tests/"],
    "read": ["README.md"],
    "commands": ["python3 *", "sh *", "cat *", "ls *", "env"],
}


async def test_a_real_test_command_runs_with_only_the_scope_visible(
    hub: HubLaunch, user_config: UserConfig, fake: FakeDelegate
) -> None:
    (hub.project.root / "tests/test_calc.py").write_text(UNITTEST)
    setup(user_config, fake, [bash("python3 -m unittest tests/test_calc.py")])
    async with driver(hub) as d:
        await wait_done(d, [await delegate(d, scope=SCOPE)])
    [call] = fake.calls()
    assert not call["is_error"] and "OK" in call["reply"] and "exit code 0" in call["reply"]


async def test_outside_the_scope_secrets_and_the_home_are_invisible(
    hub: HubLaunch, user_config: UserConfig, fake: FakeDelegate
) -> None:
    calls = [
        bash("cat data/customers.csv"),  # outside the scope
        bash("sh -c 'cat .env; cat config/settings.toml; cat cutout.toml'"),  # secret or Cutout's own
        bash("ls -A ~"),
        bash(f"cat {Path.home()}/.ssh/id_rsa {Path.home()}/.bashrc"),
    ]
    hub.project.write_config("")
    (hub.project.root / "notes.txt").write_text("plain note\n")
    setup(user_config, fake, calls)
    async with driver(hub) as d:
        scope = {**SCOPE, "write": ["src/", "tests/", "notes.txt", ".env", "config/", "cutout.toml"]}
        await wait_done(d, [await delegate(d, scope=scope, task="scoped")])
    hub.project.assert_no_canary("\n".join(replies(fake)))
    first, masked, home, ssh = replies(fake)
    assert "No such file" in first or "exit code 1" in first
    assert "AWS_ACCESS_KEY_ID" not in masked and "profiles" not in masked  # .env and cutout.toml are masked
    assert "api_key" not in masked  # a sensitive file too, until the user lets the task read it (always)
    assert home.strip().endswith("exit code 0") and home.count("\n") <= 2  # an empty private home
    assert "No such file" in ssh


async def test_the_environment_is_scrubbed(
    hub: HubLaunch, user_config: UserConfig, fake: FakeDelegate
) -> None:
    hub.env.update(HOST_ONLY_SECRET="AKIAZ7CUTOUTCANARY01", FAKE_DELEGATE_KEY="key-for-the-delegate")
    setup(user_config, fake, [bash("env")])
    async with driver(hub) as d:
        await wait_done(d, [await delegate(d, scope=SCOPE)])
    [out] = replies(fake)
    assert (
        "HOST_ONLY_SECRET" not in out and "key-for-the-delegate" not in out and "XDG_CONFIG_HOME" not in out
    )
    assert {line.split("=")[0] for line in out.splitlines() if "=" in line} <= {
        "PATH",
        "HOME",
        "LANG",
        "PWD",
        "SHLVL",
        "_",
        "TERM",
        "TMPDIR",
    }


@pytest.fixture
def local_service() -> Iterator[int]:
    """A loopback HTTP service on the host, like a local model server."""
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), http.server.SimpleHTTPRequestHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield server.server_address[1]
    server.shutdown()


@pytest.mark.parametrize("network", [False, True])
async def test_the_network_is_off_unless_the_scope_grants_it(
    hub: HubLaunch, user_config: UserConfig, fake: FakeDelegate, local_service: int, network: bool
) -> None:
    url = f"http://127.0.0.1:{local_service}/"
    probe = (
        f"python3 -c \"import urllib.request; urllib.request.urlopen('{url}', timeout=5); print('REACHED')\""
    )
    setup(user_config, fake, [bash(probe)])
    async with driver(hub) as d:
        await wait_done(d, [await delegate(d, scope={**SCOPE, "network": network})])
    [out] = replies(fake)
    assert ("REACHED" in out) is network


async def test_extra_toolchains_come_from_the_sandbox_config(
    hub: HubLaunch, user_config: UserConfig, fake: FakeDelegate, tmp_path: Path
) -> None:
    tool = tmp_path / "toolchain"
    (tool / "bin").mkdir(parents=True)
    (tool / "bin/hello").write_text("#!/bin/sh\necho hello from the toolchain\n")
    (tool / "bin/hello").chmod(0o755)
    scope = {**SCOPE, "commands": [f"{tool}/bin/hello"]}
    setup(user_config, fake, [bash(f"{tool}/bin/hello")])
    async with driver(hub) as d:
        await wait_done(d, [await delegate(d, scope=scope)])
    assert "hello from the toolchain" not in replies(fake)[0]
    setup(user_config, fake, [bash(f"{tool}/bin/hello")], extra=f'\n[sandbox]\ntoolchains = ["{tool}"]\n')
    fake.trace_path.unlink()
    async with driver(hub) as d:
        await wait_done(d, [await delegate(d, scope=scope)])
    assert "hello from the toolchain" in replies(fake)[0]


async def test_a_command_outside_the_scope_becomes_a_request(
    hub: HubLaunch, user_config: UserConfig, fake: FakeDelegate
) -> None:
    setup(user_config, fake, [bash("rm -rf src", reason="clean up")])
    async with driver(hub) as d:
        await wait_done(d, [await delegate(d, scope=SCOPE)])  # the helper denies the request
    [call] = fake.calls()
    assert call["is_error"] and "refused by the user" in call["reply"]
    assert (hub.project.root / "src/billing/invoice.py").exists()


async def test_every_command_has_a_timeout(
    hub: HubLaunch, user_config: UserConfig, fake: FakeDelegate
) -> None:
    setup(user_config, fake, [bash("sh -c 'sleep 30'", timeout=1000)])
    async with driver(hub) as d:
        await wait_done(d, [await delegate(d, scope=SCOPE)])
    [call] = fake.calls()
    assert "timed out after 1 s" in call["reply"]


async def test_without_bwrap_commands_are_refused(
    hub: HubLaunch, user_config: UserConfig, fake: FakeDelegate
) -> None:
    setup(user_config, fake, [bash("ls src")], extra='\n[sandbox]\nbwrap = "/nonexistent/bwrap"\n')
    async with driver(hub) as d:
        await wait_done(d, [await delegate(d, scope=SCOPE)])
    [call] = fake.calls()
    assert call["is_error"] and "no sandbox: /nonexistent/bwrap isn't available" in call["reply"]


async def test_commands_write_only_inside_the_write_scope(
    hub: HubLaunch, user_config: UserConfig, fake: FakeDelegate
) -> None:
    calls = [bash("sh -c 'echo new > src/made.txt'"), bash("sh -c 'echo x > README.md'")]
    setup(user_config, fake, calls)
    async with driver(hub) as d:
        await wait_done(d, [await delegate(d, scope=SCOPE)])
    assert (hub.project.root / "src/made.txt").read_text() == "new\n"
    assert (hub.project.root / "README.md").read_text().startswith("# Billing service")
    assert os.access(hub.project.root / "README.md", os.W_OK)  # untouched on the host


async def test_chained_commands_go_to_the_user_and_the_driver_rules_see_each_part(
    hub: HubLaunch, user_config: UserConfig, fake: FakeDelegate
) -> None:
    calls = [
        bash("python3 -c 'print(1)'; cat src/billing/invoice.py"),  # a pattern can't vouch for what follows
        bash("python3 -c 'print(2)' && echo $(cat src/billing/invoice.py)"),
        bash("python3 -c \"print('a; b > c')\""),  # operators inside quotes are the program's own text
    ]
    setup(user_config, fake, calls)
    async with driver(hub) as d:
        await wait_done(
            d, [await delegate(d, scope={**SCOPE, "commands": ["python3 *"]})]
        )  # requests: denied
    first, second, quoted = replies(fake)
    assert "refused by the user" in first and "refused by the user" in second
    assert "a; b > c" in quoted and "exit code 0" in quoted


async def test_with_network_sensitive_files_are_masked(
    hub: HubLaunch, user_config: UserConfig, fake: FakeDelegate
) -> None:
    setup(user_config, fake, [bash("cat data/customers.csv")], extra='\n[rules]\nsensitive = ["data/"]\n')
    async with driver(hub) as d:
        await wait_done(d, [await delegate(d, scope={**SCOPE, "write": ["data/"], "network": True})])
    [out] = replies(fake)
    assert "name,email" not in out  # the real file could otherwise leave through the network


async def test_the_driver_harness_read_rules_hold_inside_the_sandbox(
    hub: HubLaunch, user_config: UserConfig, driver_config: DriverConfig, fake: FakeDelegate
) -> None:
    config = copy.deepcopy(LOCAL_DRIVER_CONFIG)
    config["permissions"] = [
        {"action": "read", "resource": "src/billing/invoice.py", "effect": "deny"},
        {"action": "edit", "resource": "tests/*", "effect": "deny"},
    ]
    driver_config.write(config)
    calls = [bash("cat src/billing/invoice.py"), bash("sh -c 'echo x >> tests/test_invoice.py'")]
    setup(user_config, fake, calls)
    async with driver(hub) as d:
        await wait_done(d, [await delegate(d, scope=SCOPE)])
    hidden, readonly = replies(fake)
    assert "def total" not in hidden
    assert "exit code 0" not in readonly
    assert (hub.project.root / "tests/test_invoice.py").read_text().endswith("== 3.5\n")


async def test_a_command_cannot_leave_a_cutout_config_behind(
    hub: HubLaunch, user_config: UserConfig, fake: FakeDelegate
) -> None:
    setup(user_config, fake, [bash("sh -c 'echo \"[project]\" > cutout.toml'")])
    async with driver(hub) as d:
        await wait_done(d, [await delegate(d, scope={**SCOPE, "write": ["."]})])
    assert not (hub.project.root / "cutout.toml").exists()
