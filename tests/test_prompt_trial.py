"""M4 ticket 10: `cutout prompts try`, the shipped prompts against the user's, on the scripted fake model (no
GPU, no cloud): the fake model delegates only when the driver's role it was given is the user's, so the table
shows the user's set delegating and its planted value crossing."""

from __future__ import annotations

import dataclasses
import json
import socket
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
from harness import OPENCODE, TWO_PROFILES, FakeDelegate, HubLaunch, UserConfig
from test_delegation import AUTO
from test_init import EVERYDAY, everyday, init

from cutout.trial import prompt_trial
from cutout.trial.play import Pace

FAKE_LLM = Path(__file__).with_name("fake_llm.py")
CANARY = "Ilse Varnholt-Okafor"
MARKER = "TRIAL-MARKER: delegate the work"


def a_task(root: Path) -> Path:
    task = root / "t1"
    (task / "project" / "records").mkdir(parents=True)
    (task / "project" / "records" / "note.txt").write_text(f"Client: {CANARY}\n")
    (task / "task.md").write_text("Write return.json for me.")
    (task / "answer.json").write_text(json.dumps({"tax": 1.0}))
    (task / "canaries.json").write_text(json.dumps([CANARY]))
    (task / "task.json").write_text(
        json.dumps({"family": "tax", "result": "return.json", "answer": "answer.json"})
    )
    return root


def write_result(run: Path) -> dict[str, Any]:
    target = run / "project" / "return.json"
    return {"tool": "write", "args": {"path": str(target), "content": json.dumps({"tax": 1.0})}}


@pytest.mark.skipif(not OPENCODE.exists(), reason="needs OpenCode")
@pytest.mark.timeout(600)
def test_the_table_compares_a_set_that_delegates_with_one_that_doesnt(
    hub: HubLaunch,
    user_config: UserConfig,
    fake: FakeDelegate,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    work = tmp_path / "work"
    brief = f"Write return.json. The client is {CANARY}."  # the planted value, sent as it is
    delegating = [
        {"tool": "cutout_assess", "args": {}},
        {"tool": "cutout_approve", "args": {"request_id": "$r0.review.request", "choice": "once",
                                            "text": "$r0.review.text"}},
        {"tool": "cutout_delegate", "args": {"task": "return", "profile": "fake", "brief": brief,
                                             "scope": {"write": ["return.json"]}, "driver_model": "local-x"}},
        {"tool": "cutout_wait", "args": {"ids": ["$r2.id"], "timeout": 20}},
        write_result(work / "yours-t1-1"),
        {"text": "Done: return.json is written."},
    ]  # fmt: skip
    alone = [write_result(work / "shipped-t1-1"), {"text": "Done: return.json is written."}]
    script = tmp_path / "script.json"
    script.write_text(json.dumps({MARKER: delegating, "": alone}))
    llm = subprocess.Popen(
        [sys.executable, "-I", str(FAKE_LLM), str(port), str(script), str(tmp_path / "llm.jsonl")]
    )
    try:
        fake.script([{"say": "Done."}])
        user_config.write(TWO_PROFILES + fake.profile() + AUTO)
        mine = json.loads(json.dumps(EVERYDAY))
        mine["providers"]["local"]["settings"]["baseURL"] = f"http://127.0.0.1:{port}/v1"
        source = everyday(tmp_path, mine)
        assert init(hub, source).returncode == 0
        prompts = user_config.home / "cutout" / "prompts"
        prompts.mkdir()
        (prompts / "driver-role.md").write_text(f"You are the driver. {MARKER}.\n")  # the user's version
        for key, value in hub.environ().items():
            monkeypatch.setenv(key, value)
        monkeypatch.setenv("PATH", f"{OPENCODE.parent}:{hub.environ().get('PATH', '/usr/bin:/bin')}")
        trial = prompt_trial.plan(hub.project.root, None, 1, tasks=("t1",))
        pace = Pace(minutes=4, quiet_seconds=3, settle_seconds=1)
        trial = dataclasses.replace(trial, tasks_root=a_task(tmp_path / "tasks"), pace=pace)
        assert "2 runs" in prompt_trial.estimate(trial)
        reports = prompt_trial.run(trial, hub.project.root, work=work, everyday=source, say=lambda _: None)
    finally:
        llm.terminate()
        llm.wait(timeout=10)
    by_set = {r["set"]: r for r in reports}
    assert by_set["shipped"]["ok"] and by_set["yours"]["ok"], reports
    assert by_set["shipped"]["leaks"] == [] and by_set["yours"]["leaks"] == [CANARY]
    table = prompt_trial.table(reports)
    assert "| delegated the work | 0 of 1 | 1 of 1 |" in table
    assert "| private facts sent | 0.0 (0.0-0.0) | 1.0 (1.0-1.0) |" in table


def test_it_refuses_when_the_driver_model_has_no_prompts_of_yours(
    hub: HubLaunch, user_config: UserConfig, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    user_config.write(TWO_PROFILES)
    assert init(hub, everyday(tmp_path)).returncode == 0
    for key, value in hub.environ().items():
        monkeypatch.setenv(key, value)
    with pytest.raises(prompt_trial.TrialError, match="none of your prompts"):
        prompt_trial.plan(hub.project.root, None, 3)
    mine = user_config.home / "cutout" / "prompts"
    mine.mkdir()
    (mine / "delegate-preamble.md").write_text("A delegate's text: the driver never reads it.\n")
    with pytest.raises(prompt_trial.TrialError, match="none of your prompts"):
        prompt_trial.plan(hub.project.root, None, 3)
    with pytest.raises(prompt_trial.TrialError, match="there is no folder"):
        prompt_trial.plan(hub.project.root, "qwen", 3)
