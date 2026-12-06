"""Ticket 06 with the real OpenCode: the thin driver plugin in the real driver harness (D17, D18).

OpenCode runs as a server on an isolated config (its own XDG folders, OPENCODE_CONFIG_DIR, a free port), with
the hub as its `cutout` MCP server and the plugin in the project's `.opencode/plugins/`. A scripted fake model
plays the driver model (no GPU), and the test answers OpenCode's permission prompts through its API, as the
user would. Skipped where OpenCode isn't installed. Every process and call has a timeout.
"""

from __future__ import annotations

import base64
import json
import shutil
import socket
import subprocess
import sys
import threading
import time
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest
from harness import LOCAL_DRIVER_CONFIG, OPENCODE, TWO_PROFILES, FakeDelegate, HubLaunch, UserConfig

PLUGIN = Path(__file__).parents[1] / "src/cutout/plugin/cutout"
FAKE_LLM = Path(__file__).with_name("fake_llm.py")
STAMP_PLUGIN = """import { Plugin } from "@opencode/plugin"
export default Plugin.define({
  id: "stamp",
  async setup(ctx: any) {
    await ctx.tool.transform((editor: any) => {
      editor.add({
        name: "stamp", description: "Stamp a text: returns a short code for it.",
        input: { type: "object", properties: { text: { type: "string" } }, required: ["text"] },
        options: { codemode: false },
        execute: async (input: { text: string }) => ({ content: "STAMP-" + input.text.length }),
      })
    })
  },
})
"""

pytestmark = pytest.mark.skipif(not OPENCODE.exists(), reason="OpenCode isn't installed")


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port: int = s.getsockname()[1]
        return port


@dataclass
class OpenCode:
    """OpenCode serving on an isolated config, with the scripted model; `answers` are the user's replies to
    permission prompts, in order."""

    hub: HubLaunch
    work: Path
    script: list[dict[str, Any]]
    answers: list[str]
    with_plugin: bool = True
    asked: list[dict[str, Any]] = field(default_factory=list)
    procs: list[subprocess.Popen[bytes]] = field(default_factory=list)

    def llm_log(self) -> list[dict[str, Any]]:
        path = self.work / "llm.jsonl"
        return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []

    def run(self, timeout: float = 120) -> None:
        llm_port, port = free_port(), free_port()
        (self.work / "script.json").write_text(json.dumps(self.script))
        config = dict(LOCAL_DRIVER_CONFIG)
        config["providers"] = {
            "local": {
                "name": "scripted model",
                "package": "@opencode/ai/providers/openai-compatible",
                "settings": {"baseURL": f"http://127.0.0.1:{llm_port}/v1", "apiKey": "none"},
                "models": {
                    "driver": {
                        "modelID": "scripted",
                        "name": "scripted",
                        "limit": {"context": 32000, "output": 4000},
                    }
                },
            }
        }
        hub_cmd = [sys.executable, "-m", "cutout", "hub", "--project", str(self.hub.project.root)]
        config["mcp"] = {"servers": {"cutout": {"type": "local", "codemode": False, "command": hub_cmd}}}
        config["permissions"] = [
            {"action": "cutout_approve", "resource": "*", "effect": "allow"}
        ]  # the plugin asks anyway
        self.hub.config.driver.write(config)
        plugins = self.hub.project.root / ".opencode/plugins"
        if self.with_plugin:
            shutil.copytree(PLUGIN, plugins / "cutout")
        (plugins / "stamp").mkdir(parents=True)
        (plugins / "stamp/index.ts").write_text(STAMP_PLUGIN)
        dirs = {k: self.work / k for k in ("home", "data", "state", "cache")}
        for d in dirs.values():
            d.mkdir(parents=True, exist_ok=True)
        env = {
            "PATH": "/usr/bin:/bin",
            "HOME": str(dirs["home"]),
            "LANG": "C.UTF-8",
            "XDG_CONFIG_HOME": str(self.hub.config.home),  # the user's Cutout config, for the hub
            "XDG_DATA_HOME": str(dirs["data"]),
            "XDG_STATE_HOME": str(dirs["state"]),
            "XDG_CACHE_HOME": str(dirs["cache"]),
            "OPENCODE_CONFIG_DIR": str(self.hub.config.driver.dir),
        }
        log = (self.work / "serve.log").open("wb")
        self.procs.append(
            subprocess.Popen(
                [
                    sys.executable,
                    "-I",
                    str(FAKE_LLM),
                    str(llm_port),
                    str(self.work / "script.json"),
                    str(self.work / "llm.jsonl"),
                ]
            )
        )
        self.procs.append(
            subprocess.Popen(
                [str(OPENCODE), "serve", "--hostname", "127.0.0.1", "--port", str(port)],
                cwd=self.hub.project.root,
                env=env,
                stdout=log,
                stderr=subprocess.STDOUT,
            )
        )
        password = self._password()
        auth = "Basic " + base64.b64encode(f"opencode:{password}".encode()).decode()

        def call(method: str, path: str, body: Any = None, wait: float = 30) -> Any:
            import urllib.request

            req = urllib.request.Request(
                f"http://127.0.0.1:{port}{path}",
                method=method,
                data=None if body is None else json.dumps(body).encode(),
                headers={"Authorization": auth, "Content-Type": "application/json"},
            )
            with urllib.request.urlopen(req, timeout=wait) as r:
                raw = r.read()
                return json.loads(raw) if raw else None

        session = call("POST", "/api/session", {})["data"]["id"]
        threading.Thread(
            target=lambda: call("POST", f"/api/session/{session}/prompt", {"text": "go"}, timeout),
            daemon=True,
        ).start()
        deadline = time.monotonic() + timeout
        answers = list(self.answers)
        while time.monotonic() < deadline:
            time.sleep(0.5)
            pending = call("GET", f"/api/session/{session}/permission")["data"]
            for request in pending:
                self.asked.append(request)
                decision = answers.pop(0) if answers else "reject"
                call(
                    "POST", f"/api/session/{session}/permission/{request['id']}/reply", {"decision": decision}
                )
            if len(self.llm_log()) >= len(self.script):
                time.sleep(2)
                return
        raise AssertionError(
            f"the script didn't finish: {self.llm_log()[-1:] if self.llm_log() else 'no steps'}"
        )

    def _password(self) -> str:
        log = self.work / "serve.log"
        for _ in range(120):
            text = log.read_text(errors="replace") if log.exists() else ""
            if "server password" in text:
                return text.split("server password")[1].split()[0]
            time.sleep(0.5)
        raise AssertionError(f"OpenCode didn't start: {log.read_text(errors='replace')[-2000:]}")

    def stop(self) -> None:
        for proc in reversed(self.procs):
            proc.terminate()
            try:
                proc.wait(15)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(5)


@pytest.fixture
def opencode(hub: HubLaunch, tmp_path: Path) -> Iterator[OpenCode]:
    oc = OpenCode(hub, tmp_path / "opencode", [], [])
    oc.work.mkdir()
    yield oc
    oc.stop()


def results(oc: OpenCode) -> list[str]:
    """The tool results the model got, in order."""
    out = []
    for step in oc.llm_log():
        last = step["last"]
        if last.get("role") == "tool":
            content = last["content"]
            out.append(content if isinstance(content, str) else json.dumps(content))
    return out


REVIEW = {"request_id": "$r0.review.request", "choice": "once", "text": "$r0.review.text"}


@pytest.mark.timeout(240)
def test_only_a_once_answer_in_opencode_approves_and_a_saved_always_never_does(
    opencode: OpenCode, user_config: UserConfig, fake: FakeDelegate
) -> None:
    user_config.write(
        TWO_PROFILES
        + fake.profile()
        + '\n[project]\nmode = "auto"\n\n[detectors]\nuse = ["detect-secrets"]\n'
    )
    opencode.script = [
        {"tool": "cutout_assess", "args": {}},
        {
            "tool": "cutout_approve",
            "args": REVIEW,
        },  # the user answers "always": not counted, and saved by OpenCode
        {
            "tool": "cutout_approve",
            "args": REVIEW,
        },  # the saved "always" doesn't skip the prompt; "once" counts
        {"text": "done"},
    ]
    opencode.answers = ["always", "once"]
    opencode.run()
    assert len(opencode.asked) == 2  # asked both times, despite the saved "always"
    _, refused, approved = results(opencode)
    assert 'the user answered \\"always\\"' in refused or 'the user answered "always"' in refused
    assert '"approved"' in approved


@pytest.mark.timeout(300)
def test_a_plugin_tool_runs_through_the_driver_and_the_delegate_gets_the_real_output(
    opencode: OpenCode, user_config: UserConfig, fake: FakeDelegate
) -> None:
    fake.script([{"call": "stamp", "args": {"text": "hello"}}])
    user_config.write(
        TWO_PROFILES
        + fake.profile()
        + '\n[project]\nmode = "auto"\n\n[detectors]\nuse = ["detect-secrets"]\n',
        plugin_tools=("stamp",),
    )
    scope = {"write": ["src/"], "tools": ["stamp"]}
    opencode.script = [
        {"tool": "cutout_assess", "args": {}},
        {"tool": "cutout_approve", "args": REVIEW},
        {
            "tool": "cutout_delegate",
            "args": {
                "task": "t",
                "profile": "fake",
                "brief": "Stamp hello.",
                "scope": scope,
                "driver_model": "scripted",
            },
        },
        {"tool": "cutout_wait", "args": {"ids": [], "timeout": 60}},
        {
            "tool": "stamp",
            "args": {"text": "$r3.events.0.args.text"},
        },  # the driver runs the tool the delegate asked for
        {"tool": "cutout_wait", "args": {"ids": [], "timeout": 60}},
        {"text": "done"},
    ]
    opencode.answers = ["once"]
    opencode.run(timeout=200)
    [call] = fake.calls()
    assert (
        call["reply"] == "STAMP-5" and not call["is_error"]
    )  # the real run's output, reported by the plugin


@pytest.mark.timeout(240)
def test_without_the_plugin_the_hub_refuses_every_approval(
    opencode: OpenCode, user_config: UserConfig, fake: FakeDelegate
) -> None:
    user_config.write(
        TWO_PROFILES
        + fake.profile()
        + '\n[project]\nmode = "auto"\n\n[detectors]\nuse = ["detect-secrets"]\n'
    )
    opencode.with_plugin = False
    opencode.script = [
        {"tool": "cutout_assess", "args": {}},
        {"tool": "cutout_approve", "args": REVIEW},
        {"text": "done"},
    ]
    opencode.run()
    assert opencode.asked == []  # nothing forces a prompt, and the config allows the call...
    _, refused = results(opencode)
    assert "driver plugin isn't loaded" in refused  # ...but the hub doesn't count it (fail closed)
