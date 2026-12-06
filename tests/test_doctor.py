"""M3 ticket 03: `cutout doctor` checks what Cutout needs and says how to fix what's missing, changing nothing
and never printing a credential's value."""

from __future__ import annotations

import http.server
import json
import subprocess
import sys
import threading
from collections.abc import Iterator
from pathlib import Path

import pytest
from harness import TWO_PROFILES, FakeDelegate, HubLaunch, UserConfig, internet
from test_init import EVERYDAY, everyday, fresh, init


@pytest.fixture
def model_server() -> Iterator[int]:
    class Models(http.server.BaseHTTPRequestHandler):
        def log_message(self, *a: object) -> None:
            return None

        def do_GET(self) -> None:
            data = b'{"data": [{"id": "some-local-model"}]}'
            self.send_response(200 if self.path.endswith("/models") else 404)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Models)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield server.server_address[1]
    server.shutdown()


def doctor(hub: HubLaunch, env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    argv = [sys.executable, "-m", "cutout", "doctor"]
    full = {**hub.environ(), **(env or {})}
    return subprocess.run(argv, capture_output=True, text=True, timeout=380, env=full, cwd=hub.project.root)


def lines(ran: subprocess.CompletedProcess[str], word: str) -> list[str]:
    return [line for line in ran.stdout.splitlines() if word in line]


def setup(hub: HubLaunch, user_config: UserConfig, tmp_path: Path, port: int, extra: str = "") -> None:
    fresh(user_config)
    mine = json.loads(json.dumps(EVERYDAY))
    mine["providers"]["local"]["settings"]["baseURL"] = f"http://127.0.0.1:{port}/v1"
    assert init(hub, everyday(tmp_path, mine)).returncode == 0
    user_config.write(TWO_PROFILES + extra)


def test_doctor_reports_what_works_and_what_to_fix(
    hub: HubLaunch, user_config: UserConfig, tmp_path: Path, model_server: int
) -> None:
    setup(hub, user_config, tmp_path, model_server)
    ran = doctor(hub, {"CLAUDE_CODE_OAUTH_TOKEN": "secret-token-value"})
    assert "secret-token-value" not in ran.stdout + ran.stderr  # never a credential's value
    assert lines(ran, "user config")[0].startswith("ok")
    assert lines(ran, "driver config")[0].startswith("ok")
    assert lines(ran, "local model server")[0].startswith("ok")
    [token] = lines(ran, "CLAUDE_CODE_OAUTH_TOKEN")
    assert token.startswith("ok")
    [router] = lines(ran, "ROUTER_API_KEY")  # the other profile's credential isn't set
    assert router.startswith("FIX") and "export ROUTER_API_KEY" in router
    assert ran.returncode == 1  # something to fix


def test_doctor_names_a_dead_model_server_and_missing_docker(
    hub: HubLaunch, user_config: UserConfig, tmp_path: Path
) -> None:
    setup(hub, user_config, tmp_path, 9, extra='\n[delegates]\ndocker = ["/nonexistent/docker"]\n')
    ran = doctor(hub)
    assert lines(ran, "local model server")[0].startswith("FIX")
    assert lines(ran, "Docker")[0].startswith("FIX")
    assert ran.returncode == 1


def test_doctor_without_a_user_config_says_so(hub: HubLaunch, user_config: UserConfig) -> None:
    ran = doctor(hub)
    assert ran.returncode == 1 and lines(ran, "user config")[0].startswith("FIX")


@pytest.mark.skipif(not internet(), reason="the egress check needs the internet")
@pytest.mark.timeout(400)
def test_doctor_checks_a_container_profiles_egress(
    hub: HubLaunch,
    user_config: UserConfig,
    tmp_path: Path,
    model_server: int,
    fake: FakeDelegate,
    docker_cmd: list[str],
    fake_image: str,
) -> None:
    fake.script([{"say": "unused"}])  # the profile needs a scenario; the probe runs no turn
    extra = fake.in_container(fake_image, hub.project) + f"\n[delegates]\ndocker = {json.dumps(docker_cmd)}\n"
    setup(hub, user_config, tmp_path, model_server, extra)
    ran = doctor(hub, {"FAKE_DELEGATE_KEY": "key"})
    [egress] = lines(ran, "egress (profile fake)")
    assert egress.startswith("ok") and "host, LAN and metadata refused" in egress, ran.stdout
