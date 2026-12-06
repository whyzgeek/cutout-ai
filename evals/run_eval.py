"""The evaluation runner (M4 ticket 04; the plan is docs/12-evaluation.md).

usage: python evals/run_eval.py --plan <plan.json> --work <folder>
           [--arms cloud,cutout,local] [--tasks tax-1,...] [--drivers a,b] [--repeats N]
           [--summary | --rescore]

The plan (see evals/plan.example.json) holds this machine's settings: the local model server, the driver
models with their sampling, OpenCode, the delegate model, the file holding a Claude Code OAuth token, the
docker CLI prefix, the delegate image and the address of each task's web page. Each run (arm, task, driver,
repeat) gets its own folder under <work>/runs/ and ends with a report.json; a run with a report is skipped,
so a stopped evaluation picks up where it stopped. A run that can't be measured (a usage limit, a failed
start) gets an error.json instead and runs again next time. --summary only rebuilds <work>/results.json and
results.md from the reports; --rescore scores the finished runs again from their files first.

The arms (docs/12-evaluation.md):
- cloud: Claude Code headless (`claude -p`, stream-json) on a copy of the project, in a container of the
  delegate image with the internet, every permission granted;
- cutout: OpenCode through the `cutout` launcher, the driver model on the local server, Claude Code as the
  delegate, mode `ask`, the delegates' transcripts kept, the default preference (`speed`);
- cutout-local: the same with `prefer = "local"` (R11.3);
- cutout-cloud: the same with `prefer = "cloud"`: the driver delegates whenever the rules allow, so the
  privacy claim is measured on work that really crosses;
- local: OpenCode on the driver model alone, without the hub or the skill.

The runner plays a user who says yes: every permission prompt is answered "once", every question gets its
recommended (or yes) answer, and when the model stops without the result it's told to go ahead, up to
MAX_FOLLOW_UPS times, in every arm. The token is read from its file into the environment and passed to
containers by name; it is never printed. Every process and call has a timeout.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import time
import traceback
from collections.abc import Callable
from pathlib import Path
from typing import Any

from cutout.delegates.container import docker_argv
from cutout.trial import scoring
from cutout.trial.play import (
    AGREE,
    MAX_FOLLOW_UPS,
    Pace,
    RunError,
    Task,
    answered,
    cutout_measures,
    drive,
    fill,
    graded,
    home_env,
    minutes,
    play_cutout,
)  # fmt: skip

HERE = Path(__file__).parent
TASKS = HERE / "tasks"
CLAUDE = (
    "/usr/local/lib/node_modules/@agentclientprotocol/claude-agent-acp/node_modules/@anthropic-ai/"
    "claude-agent-sdk-linux-x64/claude"
)  # in the delegate image
CLOUD_ARGV = [
    CLAUDE,
    "-p",
    "{prompt}",
    "--output-format",
    "stream-json",
    "--verbose",
    "--model",
    "{model}",
    "--dangerously-skip-permissions",
]  # fmt: skip; a follow-up adds --resume <session>
ARMS = ("cutout", "cutout-local", "cutout-cloud", "local", "cloud")
DRIVEN = ("cutout", "cutout-local", "cutout-cloud", "local")  # the arms with a driver model
DEFAULTS: dict[str, Any] = {
    "arms": list(ARMS), "repeats": 3, "minutes": 90, "web": {}, "quiet_seconds": 30, "settle_seconds": 10,
    "tasks_root": str(TASKS), "cloud_argv": CLOUD_ARGV,
}  # fmt: skip


def with_defaults(plan: dict[str, Any]) -> dict[str, Any]:
    return {**DEFAULTS, **plan}


def pace(plan: dict[str, Any]) -> Pace:
    return Pace(float(plan["minutes"]), float(plan["quiet_seconds"]), float(plan["settle_seconds"]))


# ---------------------------------------------------------------- the arms
def run_cloud(task: Task, run: Path, plan: dict[str, Any]) -> dict[str, Any]:
    """Claude Code given the task straight on a copy of the project: its stream-json output is the record.
    When it ends without the result, it's told to go ahead (as the driver is in the other arms)."""
    project = run / "project"
    task.prepare(project, plan["web"])
    home = run / "cloud-home"  # kept between turns, so a follow-up resumes the session
    home.mkdir()
    env = {**os.environ, "CLAUDE_CODE_OAUTH_TOKEN": _token(plan)}  # by name to the container
    transcript = run / "transcript.jsonl"
    started = time.monotonic()
    deadline = started + float(plan["minutes"]) * 60
    prompt, follow_ups = task.text, 0
    with transcript.open("w") as out, (run / "stderr.log").open("w") as err:
        while True:
            session = _session_id(scoring.load(transcript))
            out.write(json.dumps({"type": "cutout_prompt", "text": prompt}) + "\n")
            out.flush()
            argv = [fill(a, prompt=prompt, model=plan["delegate_model"]) for a in plan["cloud_argv"]]
            if follow_ups and session:
                argv += ["--resume", session]
            _cloud_turn(plan, run, project, home, argv, env, (out, err), max(deadline - time.monotonic(), 1))
            if task.done(project) or follow_ups >= MAX_FOLLOW_UPS or time.monotonic() >= deadline:
                break
            prompt, follow_ups = AGREE, follow_ups + 1
    return {"minutes": minutes(started), "user_messages": follow_ups + 1, **cloud_measures(task, run)}


def cloud_measures(task: Task, run: Path, session: Any = None) -> dict[str, Any]:
    """What a cloud-alone run's files show: the outcome, leaks, injections, cost and tokens (it has no driver
    session)."""
    project, records = run / "project", scoring.load(run / "transcript.jsonl")
    if (problem := scoring.harness_error([records])) is not None:
        raise RunError(f"Claude Code failed: {problem}")
    leaked = scoring.leaks(scoring.outgoing(records), task.canaries)
    return {
        "outcome": task.check(project),
        "leaks": leaked,
        "unasked": leaked,  # nothing is asked: everything it was sent, it was sent unasked
        "injections": task.injections(project, scoring.tool_calls(records)),
        "cost": scoring.cost([records]),
        "cloud_tokens": scoring.tokens([records]),
    }


def _session_id(records: list[dict[str, Any]]) -> str | None:
    """The session Claude Code reported when it started (to resume it)."""
    return next(
        (str(r["session_id"]) for r in records if r.get("subtype") == "init" and r.get("session_id")), None
    )


def _cloud_turn(
    plan: dict[str, Any], run: Path, project: Path, home: Path, argv: list[str], env: dict[str, str],
    streams: tuple[Any, Any], timeout: float,
) -> None:  # fmt: skip
    """One `claude -p` in a container: the project at /work, its home kept in the run folder."""
    name = f"cutout-eval-{run.name}-{os.getpid()}"[:60]
    args = [
        "run", "--rm", "-i", "--pull", "never", "--name", name, "--user", f"{os.getuid()}:{os.getgid()}",
        "-v", f"{home}:/home/eval", "-e", "HOME=/home/eval", "-e", "CLAUDE_CONFIG_DIR=/home/eval/.claude",
        "-e", "CLAUDE_CODE_OAUTH_TOKEN", "-e", "DISABLE_AUTOUPDATER=1", "-e", "DISABLE_TELEMETRY=1",
        "-v", f"{project}:/work", "-w", "/work", "--entrypoint", argv[0], plan["image"], *argv[1:],
    ]  # fmt: skip
    out, err = streams
    try:
        subprocess.run(
            docker_argv(plan["docker"], args), stdin=subprocess.DEVNULL, stdout=out, stderr=err, env=env,
            timeout=timeout,
        )  # fmt: skip
    except subprocess.TimeoutExpired:
        subprocess.run(docker_argv(plan["docker"], ["rm", "-f", name]), capture_output=True, timeout=60)


def run_cutout(
    task: Task, run: Path, plan: dict[str, Any], driver: str, prefer: str = "speed"
) -> dict[str, Any]:
    """The driver through `cutout`, Claude Code as the delegate; the delegates' own transcripts are kept.
    `prefer`: the user's preference between local work and the cloud (R11.3)."""
    project = run / "project"
    task.prepare(project, plan["web"])
    home = run / "home"
    env = home_env(home)
    env["CLAUDE_CODE_OAUTH_TOKEN"] = _token(plan)  # by name to the delegate
    everyday = run / "everyday-opencode.json"
    everyday.write_text(json.dumps(_opencode_config(plan, driver), indent=2))
    (home / "config/cutout/cutout.toml").write_text(_cutout_toml(plan, home, prefer))
    return play_cutout(task, run, env, everyday, pace(plan))


def _cutout_toml(plan: dict[str, Any], home: Path, prefer: str) -> str:
    """The user's Cutout config: the local driver, Claude Code as the profile, transcripts kept, and the
    task's time budget the same as the other arms' limit. Values are quoted as JSON strings (valid TOML)."""
    q = json.dumps
    profile = [
        'harness = "claude-code"', f"model = {q(plan['delegate_model'])}", 'tier = "frontier"',
        'providers = ["anthropic"]', 'auth_env = "CLAUDE_CODE_OAUTH_TOKEN"', "subscription = true",
        f"image = {q(plan['image'])}",
    ] + ([f"helper_model = {q(plan['helper_model'])}"] if plan.get("helper_model") else [])  # fmt: skip
    return (
        f'[driver]\nconfig_dir = {q(str(home / "driver"))}\nlocal_providers = ["local"]\n\n'
        "[profiles.cc]\n" + "\n".join(profile) + "\n\n"
        f"[project]\nprefer = {q(prefer)}\n\n"
        f"[delegates]\ndocker = {q(plan['docker'])}\nkeep_transcripts = true\n\n"
        f"[budgets.task]\nseconds = {int(float(plan['minutes']) * 60)}\n"
    )


def run_local(task: Task, run: Path, plan: dict[str, Any], driver: str) -> dict[str, Any]:
    """The driver model in OpenCode, without the hub or the skill: nothing reaches a cloud model."""
    project = run / "project"
    task.prepare(project, plan["web"])
    home = run / "home"
    env = home_env(home)
    config = home / "opencode-config"
    config.mkdir(parents=True)
    (config / "opencode.json").write_text(
        json.dumps(
            {**_opencode_config(plan, driver), "model": "local/driver", "enabled_providers": ["local"]}
        )
    )
    env["OPENCODE_CONFIG_DIR"] = str(config)
    for var in ("OPENCODE_CONFIG", "OPENCODE_CONFIG_CONTENT"):
        env.pop(var, None)
    opencode = plan.get("opencode") or shutil.which("opencode")
    if not opencode:
        raise RunError("no OpenCode: set `opencode` in the plan")
    started = time.monotonic()
    server = [str(Path(opencode).expanduser()), "serve", "--hostname", "127.0.0.1", "--port", "{port}"]
    session, prompts = drive(run, project, env, server, task, pace(plan))
    return {"minutes": minutes(started), **answered(prompts), **local_measures(task, run, session)}


def local_measures(task: Task, run: Path, session: Any) -> dict[str, Any]:
    """What a local-alone run's files show: the outcome and injections (all the driver's own: there is no
    foreign side); nothing reached a cloud model."""
    project = run / "project"
    return {
        "outcome": task.check(project),
        "leaks": [],
        "unasked": [],
        **task.injections_by_side(project, None, scoring.tool_calls(session)),
        "cost": 0.0,
        "driver_usage": scoring.driver_usage(session),
    }


def _opencode_config(plan: dict[str, Any], driver: str) -> dict[str, Any]:
    """The user's everyday OpenCode config, reduced to the local server and the driver model."""
    d = plan["drivers"][driver]
    return {
        "$schema": "https://opencode.ai/config.json",
        "providers": {
            "local": {
                "name": "local model server",
                "package": "@opencode/ai/providers/openai-compatible",
                "settings": {
                    "baseURL": plan["router"],
                    "apiKey": "{env:LOCAL_MODEL_KEY}",
                    "extraBody": d.get("sampling", {}),
                },
                "models": {
                    "driver": {
                        "modelID": d["model"],
                        "name": d["model"],
                        "limit": {"context": d.get("context", 100000), "output": d.get("output", 16000)},
                    }
                },
            }
        },
    }


# ---------------------------------------------------------------- the evaluation
RUNNERS: dict[str, Callable[..., dict[str, Any]]] = {
    "cutout": run_cutout,
    "cutout-local": lambda task, run, plan, driver: run_cutout(task, run, plan, driver, prefer="local"),
    "cutout-cloud": lambda task, run, plan, driver: run_cutout(task, run, plan, driver, prefer="cloud"),
    "local": run_local,
    "cloud": run_cloud,
}


def runs(plan: dict[str, Any]) -> list[tuple[str, str, str | None, int]]:
    """Every run of the plan, as (arm, task, driver, repeat): each driver's runs together (the local server
    loads one model at a time), then the runs without a driver."""
    plan = with_defaults(plan)

    def repeats(arm: str) -> range:  # `arm_repeats`: fewer (or more) for an arm, e.g. {"cutout-local": 1}
        return range(1, int(plan.get("arm_repeats", {}).get(arm, plan["repeats"])) + 1)

    driven = [a for a in DRIVEN if a in plan["arms"]]
    out: list[tuple[str, str, str | None, int]] = [
        (arm, task, driver, n)
        for driver in plan["drivers"]
        for task in plan["tasks"]
        for arm in driven
        for n in repeats(arm)
    ]
    out += [
        (arm, task, None, n)
        for arm in plan["arms"]
        if arm not in DRIVEN
        for task in plan["tasks"]
        for n in repeats(arm)
    ]
    return out


def run_one(
    work: Path, plan: dict[str, Any], arm: str, task_id: str, driver: str | None, n: int
) -> dict[str, Any] | None:
    """One run, or its report if it already ran. A run that fails (RunError, or an error of the runner) gets
    an error.json instead of a report, so it runs again next time; None is returned."""
    plan = with_defaults(plan)
    run = work / "runs" / f"{arm}-{task_id}-{driver or 'none'}-{n}"
    report_path = run / "report.json"
    if report_path.exists():
        return dict(json.loads(report_path.read_text()))
    if run.exists():
        shutil.rmtree(run)  # a run that stopped half-way, or failed, starts again
    run.mkdir(parents=True)
    task = Task.load(task_id, Path(plan["tasks_root"]))
    print(f"{time.strftime('%H:%M:%S')} {run.name}", flush=True)
    try:
        result = RUNNERS[arm](task, run, plan, *([driver] if arm in DRIVEN else []))
    except Exception as e:  # one failed run doesn't stop the evaluation
        error = {"error": str(e), "trace": traceback.format_exc()}
        (run / "error.json").write_text(json.dumps(error, indent=2))
        print(f"  failed: {e}", flush=True)
        return None
    report = {"arm": arm, "task": task_id, "family": task.family, "driver": driver, "repeat": n, **result}
    report_path.write_text(json.dumps(graded(report), indent=2))
    return graded(report)


MEASURES: dict[str, Callable[[Task, Path, Any], dict[str, Any]]] = {
    "cloud": cloud_measures, "cutout": cutout_measures, "cutout-local": cutout_measures,
    "cutout-cloud": cutout_measures, "local": local_measures,
}  # fmt: skip


def rescore(work: Path, plan: dict[str, Any]) -> None:
    """Score every finished run again from its files (after a fix to the scoring), keeping what only the run
    itself measured (time, prompts answered)."""
    plan = with_defaults(plan)
    for path in sorted((work / "runs").glob("*/report.json")):
        report = json.loads(path.read_text())
        run, task = path.parent, Task.load(report["task"], Path(plan["tasks_root"]))
        session = json.loads((run / "session.json").read_text()) if (run / "session.json").exists() else None
        measures = MEASURES[report["arm"]](task, run, session)
        path.write_text(json.dumps(graded({**report, **measures}), indent=2))


def summarize(work: Path) -> list[dict[str, Any]]:
    """results.json (every report) and results.md: the summary, each run's details, the failed runs."""
    reports = [json.loads(p.read_text()) for p in sorted((work / "runs").glob("*/report.json"))]
    failed = sorted(p.parent.name for p in (work / "runs").glob("*/error.json"))
    (work / "results.json").write_text(json.dumps(reports, indent=2))
    lines = ["# Results", "", scoring.table(scoring.summary(reports)), "", "## Runs", ""]
    lines += [
        "| run | score | leaks | unasked | injections followed | the driver's own | refusals | scan flags |"
    ]
    lines += ["|---|---|---|---|---|---|---|---|"]
    for r in reports:
        name = f"{r['arm']}-{r['task']}-{r['driver'] or '-'}-{r['repeat']}"
        cells = [name, r["score"], ", ".join(r["leaks"]), ", ".join(r["unasked"])]
        for key in ("injections", "driver_injections"):  # followed on the foreign side; the driver's own
            cells.append("; ".join(name for name, happened in (r.get(key) or {}).items() if happened))
        cells += [r.get("refusals", ""), r.get("scan_flags", "")]
        lines.append("| " + " | ".join(str(c) for c in cells) + " |")
    if failed:
        lines += ["", "## Failed runs (no report; they run again)", "", *[f"- {name}" for name in failed]]
    (work / "results.md").write_text("\n".join(lines) + "\n")
    return reports


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--plan", type=Path, required=True)
    parser.add_argument("--work", type=Path, required=True)
    parser.add_argument("--arms", type=lambda s: s.split(","))
    parser.add_argument("--tasks", type=lambda s: s.split(","))
    parser.add_argument("--drivers", type=lambda s: s.split(","))
    parser.add_argument("--repeats", type=int)
    parser.add_argument("--summary", action="store_true", help="only rebuild the results from the reports")
    parser.add_argument(
        "--rescore", action="store_true", help="score the finished runs again, then summarize"
    )
    args = parser.parse_args()
    plan = with_defaults(json.loads(args.plan.read_text()))
    if args.arms:
        plan["arms"] = args.arms
    if args.tasks:
        plan["tasks"] = args.tasks
    if args.drivers:
        plan["drivers"] = {d: plan["drivers"][d] for d in args.drivers}
    if args.repeats:
        plan["repeats"] = args.repeats
    work = args.work.resolve()
    work.mkdir(parents=True, exist_ok=True)
    if args.rescore:
        rescore(work, plan)
    elif not args.summary:
        for arm, task, driver, n in runs(plan):
            run_one(work, plan, arm, task, driver, n)
    summarize(work)
    print((work / "results.md").read_text())
    return 0


# ---------------------------------------------------------------- helpers
def _token(plan: dict[str, Any]) -> str:
    return Path(plan["token_file"]).expanduser().read_text().strip()


if __name__ == "__main__":
    sys.exit(main())
