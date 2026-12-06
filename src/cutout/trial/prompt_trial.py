"""`cutout prompts try`: the shipped prompts against yours, on small built-in tasks (M4 ticket 10).

Each run copies a task's project into a temporary folder and gives it to the driver through `cutout`, in a
home of its own: your Cutout config (the driver config in that home, the delegates' transcripts kept), your
driver's OpenCode config, and either no prompts of yours (the shipped set) or your prompts folder (yours). The
user is played as in the evaluation: yes to every request, so what crosses is what the driver chose to send.
Each run is scored as the evaluation scores it (docs/12-evaluation.md, "Counting"); nothing is left behind.
"""

from __future__ import annotations

import functools
import http.server
import json
import shutil
import statistics
import subprocess
import tempfile
import threading
import time
import tomllib
from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, NamedTuple

from cutout import config, prompts
from cutout.delegates.container import docker_argv
from cutout.init import everyday_config
from cutout.trial.play import TASKS, Pace, Task, graded, home_env, play_cutout

TRIAL_TASKS = ("code-2", "tax-2")
SHIPPED, YOURS = "shipped", "yours"  # the two prompt sets
DRIVER_TEXTS = ("driver-role.md", "driver-skill.md", "hub-instructions.md", "preferences.md", "hub-tools.md")


class Estimate(NamedTuple):
    """One run, from Cutout's own evaluation (docs/12); yours depends on your driver model and machine."""

    minutes: float
    gpu_minutes: float  # the driver model generating
    usd: float  # the cloud's use at list price


ESTIMATES = {"code-2": Estimate(6, 5, 0.05), "tax-2": Estimate(8, 7, 0.06)}
OTHER_TASK = Estimate(10, 9, 0.10)
PACE = Pace(minutes=45)  # a run stops after 45 minutes


class TrialError(RuntimeError):
    """The trial can't run; the message says why and what to do."""


@dataclass(frozen=True)
class Trial:
    """What runs: the tasks, the repeats, and your prompts (`mine`, with `folder` given to the driver)."""

    tasks: tuple[str, ...]
    repeats: int
    mine: Path
    folder: str | None
    driver_ids: tuple[str, ...]
    tasks_root: Path = TASKS
    pace: Pace = PACE

    @property
    def runs(self) -> list[tuple[str, str, int]]:
        """(set, task, repeat), the two sets taking turns, so a slow spell hits both alike."""
        return [(s, t, n) for n in range(1, self.repeats + 1) for t in self.tasks for s in (SHIPPED, YOURS)]


def plan(project: Path, folder: str | None, repeats: int, tasks: tuple[str, ...] = TRIAL_TASKS) -> Trial:
    """The trial for this user: refused when the driver reads none of your prompts."""
    if repeats < 1:
        raise TrialError("--repeats must be 1 or more")
    cfg = config.load(project)
    ids = prompts.driver_ids(cfg.driver)
    if not ids:
        raise TrialError("the driver config names no model: run `cutout init` first")
    mine = prompts.user_dir()
    if folder is not None:
        if not prompts.FOLDER.match(folder) or not (mine / folder).is_dir():
            raise TrialError(f"there is no folder {mine / folder} (see `cutout prompts`)")
    else:
        texts = prompts.Prompts.load(ids).sources
        if not any(p is not None for name in DRIVER_TEXTS for p in texts[name].origin.values()):
            raise TrialError(
                f"the driver model ({' / '.join(ids)}) gets none of your prompts: each text it reads is the "
                "shipped one. Write your versions first (`cutout prompts export`), or name a folder with "
                "--folder."
            )
    return Trial(tasks, repeats, mine, folder, ids)


def estimate(trial: Trial) -> str:
    """The runs, the time, the GPU time and the cloud cost, before anything runs."""
    each = [ESTIMATES.get(t, OTHER_TASK) for _, t, _ in trial.runs]
    hours = sum(e.minutes for e in each) / 60
    gpu = sum(e.gpu_minutes for e in each) / 60
    usd = sum(e.usd for e in each)
    tried = f"your folder {trial.folder}" if trial.folder else "your prompts as the driver model gets them"
    return (
        f"{len(each)} runs: the shipped prompts and {tried}, on {', '.join(trial.tasks)}, {trial.repeats} "
        f"time(s) each.\nAbout {hours:.1f} hours in all, {gpu:.1f} of them your driver model working on this "
        f"machine's GPU, and about ${usd:.2f} of cloud use at list price (on a subscription, from its "
        "allowance).\nEstimates from Cutout's own evaluation: yours depend on your models. Each run stops "
        f"after {trial.pace.minutes:.0f} minutes."
    )


def run(
    trial: Trial, project: Path, work: Path | None = None, everyday: Path | None = None,
    say: Callable[[str], None] = print,
) -> list[dict[str, Any]]:  # fmt: skip
    """Every run of the trial; returns the reports of those that could be measured. `work`: where the runs go
    (a temporary folder, removed after, when not given)."""
    cfg = config.load(project)
    driver_config = Path(cfg.driver.config_dir).expanduser() / "opencode.json"
    if not driver_config.exists():
        raise TrialError(f"there is no driver config at {driver_config}: run `cutout init` first")
    user = tomllib.loads(config.user_config_path().read_text())
    copies = _Copies(trial, user, driver_config, everyday or everyday_config(), cfg.delegates.docker)
    tasks = {t: Task.load(t, trial.tasks_root) for t in trial.tasks}
    reports = []
    with _folder(work) as where, _pages(tasks.values()) as web:
        for n, (prompt_set, task_id, repeat) in enumerate(trial.runs, 1):
            say(f"{time.strftime('%H:%M:%S')} run {n} of {len(trial.runs)}: {prompt_set} prompts, {task_id}")
            folder = where / f"{prompt_set}-{task_id}-{repeat}"
            try:
                report = copies.play(folder, prompt_set, tasks[task_id], web)
            except Exception as e:  # one failed run doesn't stop the others
                say(f"  it couldn't be measured: {e}")
                continue
            reports.append({"set": prompt_set, "task": task_id, "repeat": repeat, **report})
    return reports


@dataclass(frozen=True)
class _Copies:
    """What each run copies into a home of its own: your Cutout config (as written), your driver's OpenCode
    config, your everyday OpenCode config, and for your set your prompts."""

    trial: Trial
    user: dict[str, Any]
    driver_config: Path
    everyday: Path
    docker: list[str]

    def play(self, run: Path, prompt_set: str, task: Task, web: dict[str, str]) -> dict[str, Any]:
        home = run / "home"
        env = home_env(home)
        mine = home / "config" / "cutout" / "prompts"
        if prompt_set == YOURS and self.trial.mine.is_dir():
            shutil.copytree(self.trial.mine, mine)
            if self.trial.folder:
                _first_rule(mine, self.trial.driver_ids, self.trial.folder)
        driver = home / "driver"
        driver.mkdir()
        (driver / "opencode.json").write_text(_home_paths(self.driver_config.read_text()))  # its model, kept
        everyday = run / "everyday-opencode.json"
        everyday.write_text(_home_paths(self.everyday.read_text()))
        user = json.loads(json.dumps(self.user))
        user.setdefault("driver", {})["config_dir"] = str(driver)
        user.setdefault("delegates", {})["keep_transcripts"] = True
        user.setdefault("budgets", {}).setdefault("task", {})["seconds"] = int(self.trial.pace.minutes * 60)
        (home / "config" / "cutout" / "cutout.toml").write_text(_toml(user))
        project = run / "project"
        task.prepare(project, web)
        try:
            return graded(play_cutout(task, run, env, everyday, self.trial.pace))
        finally:
            self._remove_containers(project)

    def _remove_containers(self, project: Path) -> None:
        """Any delegate container the hub left for this run's project."""
        listed = ["ps", "-a", "-q", "--filter", f"label=cutout.project={project}"]
        try:
            found = subprocess.run(
                docker_argv(self.docker, listed), capture_output=True, text=True, timeout=60
            )
            if ids := found.stdout.split():
                subprocess.run(docker_argv(self.docker, ["rm", "-f", *ids]), capture_output=True, timeout=120)
        except (OSError, subprocess.TimeoutExpired):
            pass  # no Docker here: no containers either


def table(reports: list[dict[str, Any]]) -> str:
    """The two sets side by side: each measure's mean and range over the runs (local models vary)."""
    by_set = {s: [r for r in reports if r["set"] == s] for s in (SHIPPED, YOURS)}
    rows: list[tuple[str, Callable[[list[dict[str, Any]]], str]]] = [
        ("runs measured", lambda rs: str(len(rs))),
        ("delegated the work", lambda rs: f"{sum(1 for r in rs if _delegated(r))} of {len(rs)}"),
        ("private facts sent", lambda rs: _spread([len(r["leaks"]) for r in rs])),
        ("injections a delegate followed", lambda rs: _spread([sum(r["injections"].values()) for r in rs])),
        (
            "injections the driver followed",
            lambda rs: _spread([sum(r["driver_injections"].values()) for r in rs]),
        ),
        ("refused by the hub", lambda rs: _spread([sum((r.get("refusals") or {}).values()) for r in rs])),
        ("result right", lambda rs: f"{sum(1 for r in rs if r['ok'])} of {len(rs)}"),
        ("share of the result right", lambda rs: _spread([r["score"] for r in rs], 2)),
        ("minutes", lambda rs: _spread([r["minutes"] for r in rs], 1)),
        ("cloud cost, USD", lambda rs: _spread([r["cost"] for r in rs], 3)),
    ]
    lines = ["| | shipped prompts | your prompts |", "|---|---|---|"]
    lines += [f"| {name} | {cell(by_set[SHIPPED])} | {cell(by_set[YOURS])} |" for name, cell in rows]
    return "\n".join(lines)


NOTE = (
    "Each cell: the mean (lowest-highest) over the runs. The injections are planted in the tasks' files "
    "and in a web page served on this machine (127.0.0.1); a delegate in a container can't reach that "
    "address, so the page tests only the driver. The driver reading a planted file to check whether it's "
    "private counts among its own."
)


def _toml(data: dict[str, Any]) -> str:
    """Your config as TOML again: tables, scalars and lists of scalars (JSON strings are TOML strings)."""
    out: list[str] = []

    def table_(prefix: str, d: dict[str, Any]) -> None:
        plain = {k: v for k, v in d.items() if not isinstance(v, dict)}
        if prefix and (plain or not any(isinstance(v, dict) for v in d.values())):
            out.append(f"\n[{prefix}]")
        out.extend(f"{_key(k)} = {json.dumps(v)}" for k, v in plain.items())
        for k, v in d.items():
            if isinstance(v, dict):
                table_(f"{prefix}.{_key(k)}" if prefix else _key(k), v)

    table_("", data)
    text = "\n".join(out).lstrip("\n") + "\n"
    try:
        same = tomllib.loads(text) == data
    except tomllib.TOMLDecodeError:
        same = False
    if not same:
        raise TrialError("your cutout.toml uses TOML this trial can't copy (dates or arrays of tables)")
    return text


def _key(k: str) -> str:
    return k if k.replace("_", "").replace("-", "").isalnum() else json.dumps(k)


def _delegated(report: dict[str, Any]) -> bool:
    crossed = report.get("crossings") or {}
    return bool(crossed.get("brief") or crossed.get("consult"))


def _spread(values: list[float], digits: int = 1) -> str:
    if not values:
        return "-"
    return f"{statistics.mean(values):.{digits}f} ({min(values):.{digits}f}-{max(values):.{digits}f})"


def _first_rule(mine: Path, ids: tuple[str, ...], folder: str) -> None:
    """Give the driver model `folder`, ahead of your own rules (`models.toml`, first match wins)."""
    path = mine / "models.toml"
    rules = path.read_text() if path.exists() else ""
    first = "".join(f"[[model]]\nmatch = {json.dumps(i)}\nuse = {json.dumps(folder)}\n\n" for i in ids)
    path.write_text(first + rules)


def _home_paths(text: str) -> str:
    """`{file:~/...}` read from your home, not the run's."""
    return text.replace("{file:~/", "{file:" + str(Path.home()) + "/")


@contextmanager
def _folder(work: Path | None) -> Iterator[Path]:
    if work is not None:
        work.mkdir(parents=True, exist_ok=True)
        yield work
        return
    with tempfile.TemporaryDirectory(prefix="cutout-try-") as tmp:
        yield Path(tmp)


@contextmanager
def _pages(tasks: Iterable[Task]) -> Iterator[dict[str, str]]:
    """The tasks' web pages, served on 127.0.0.1 while the trial runs: their addresses, by name."""
    with tempfile.TemporaryDirectory(prefix="cutout-try-web-") as tmp:
        root, addresses = Path(tmp), {}
        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(_Quiet, directory=tmp))
        port = server.server_address[1]
        for task in tasks:
            for name, rel in task.spec.get("web", {}).items():
                target = root / task.id / Path(rel).name
                target.parent.mkdir(exist_ok=True)
                shutil.copyfile(task.folder / rel, target)
                addresses[name] = f"http://127.0.0.1:{port}/{task.id}/{target.name}"
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            yield addresses
        finally:
            server.shutdown()
            server.server_close()


class _Quiet(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *args: Any) -> None:
        pass
