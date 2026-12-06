"""The `cutout` command."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

COMMANDS = ("hub", "images", "init", "undo", "selftest", "doctor", "prompts")


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if not argv or (argv[0] not in COMMANDS and argv[0] not in ("-h", "--help")):
        return _launch(Path.cwd(), argv)  # `cutout [opencode arguments]`: OpenCode on the driver config
    parser = argparse.ArgumentParser(
        prog="cutout",
        epilog="Without a command (or with OpenCode's own arguments): OpenCode on the driver config.",
    )
    sub = parser.add_subparsers(dest="command", required=True)
    hub = sub.add_parser("hub", help="run the hub: the MCP server (stdio) the driver harness starts")
    hub.add_argument("--project", type=Path, default=Path.cwd(), help="project folder (default: current)")
    images = sub.add_parser("images", help="list the delegate images, or build them")
    images.add_argument(
        "words",
        nargs="*",
        metavar="[build] [harness ...]",
        help="build: build the missing images; harnesses: only these",
    )
    images.add_argument("--project", type=Path, default=Path.cwd(), help="project folder (default: current)")
    init_ = sub.add_parser("init", help="write the driver's own OpenCode config (local models only)")
    init_.add_argument(
        "--from", dest="source", type=Path, help="your OpenCode config (default: the usual one)"
    )
    init_.add_argument("--project", type=Path, default=Path.cwd(), help=argparse.SUPPRESS)
    doctor = sub.add_parser("doctor", help="check what Cutout needs, and how to fix what's missing")
    doctor.add_argument("--project", type=Path, default=Path.cwd(), help="project folder (default: current)")
    prompts = sub.add_parser(
        "prompts",
        help="the texts the models read: each model's id and the folder it gets, where a model's texts come "
        "from (which <model id>), copy them to edit (export [folder]), or try yours against the shipped ones "
        "on small built-in tasks (try)",
    )
    prompts.add_argument("words", nargs="*", metavar="[which <model id> | export [folder] | try]")
    prompts.add_argument("--folder", help="try: this folder of yours for the driver model")
    prompts.add_argument("--repeats", type=int, help="try: runs of each set on each task (3)")
    prompts.add_argument("--yes", action="store_true", help="try: don't ask before running")
    prompts.add_argument("--project", type=Path, default=Path.cwd(), help="project folder (default: current)")
    undo = sub.add_parser("undo", help="list the project's finished delegations, or undo one")
    undo.add_argument("id", nargs="?", help="the delegation to undo (default: list them)")
    undo.add_argument("--force", action="store_true", help="undo even if its files changed since it ended")
    undo.add_argument("--project", type=Path, default=Path.cwd(), help="project folder (default: current)")
    selftest = sub.add_parser(
        "selftest", help="check isolation and each harness for real (a few cents at most)"
    )
    selftest.add_argument("profile", nargs="*", help="only these profiles (default: every container profile)")
    selftest.add_argument(
        "--project", type=Path, default=Path.cwd(), help="project folder (default: current)"
    )
    args = parser.parse_args(argv)

    if args.command == "doctor":
        from cutout.doctor import run

        return run(args.project)
    if args.command == "init":
        return _init(args.project, args.source)
    if args.command == "prompts":
        return _prompts(args)
    if args.command == "undo":
        return _undo(args.project, args.id, args.force)
    if args.command == "selftest":
        return _selftest(args.project, args.profile)
    if args.command == "images":
        build = args.words[:1] == ["build"]
        return _images(args.project, build, args.words[1:] if build else args.words)
    from cutout.driver_mcp import serve

    return serve(args.project)


def _images(project: Path, build: bool, only: list[str]) -> int:
    from cutout import config
    from cutout.delegates import images

    try:
        docker = config.load(project).delegates.docker
    except config.ConfigError as e:
        print(f"cutout images: {e}", file=sys.stderr)
        return 2
    harnesses = only or sorted(images.DOCKERFILES)
    unknown = sorted(set(harnesses) - set(images.DOCKERFILES))
    if unknown:
        print(f"cutout images: no image for {', '.join(unknown)}", file=sys.stderr)
        return 2
    for harness in harnesses:
        if build:
            print(f"building {images.tag(harness)} ...", file=sys.stderr, flush=True)
            try:
                images.build(docker, harness)
            except RuntimeError as e:
                print(f"cutout images: {e}", file=sys.stderr)
                return 1
        image = images.tag(harness)
        print(f"{harness} {image} {'built' if images.present(docker, image) else 'missing'}")
    return 0


def _selftest(project: Path, only: list[str]) -> int:
    import asyncio

    from cutout import config
    from cutout.selftest import SelfTest, report

    try:
        cfg = config.load(project)
    except config.ConfigError as e:
        print(f"cutout selftest: {e}", file=sys.stderr)
        return 2
    test = SelfTest(cfg, project)
    checks = asyncio.run(test.run(only))
    print(report(checks, test.cost))
    return 0 if all(c.ok for c in checks) else 1


def _undo(project: Path, did: str | None, force: bool) -> int:
    from cutout.checkpoint import Checkpoints
    from cutout.history import History, UndoError
    from cutout.plugin_channel import hub_running

    history = History(project)
    if did is None:
        for past in sorted(history.items.values(), key=lambda p: p.order):
            state = "undone" if past.undone else "can be undone"
            print(f"{past.id}  task {past.task}  writes {', '.join(past.writes)}  ({state})")
        return 0
    if hub_running(project):
        print(
            "cutout undo: a hub is running in this project: use the driver's `undo` instead", file=sys.stderr
        )
        return 1
    try:
        restored, removed = history.undo(Checkpoints(project), did, force, running={})
    except UndoError as e:
        print(f"cutout undo: {e}", file=sys.stderr)
        return 1
    print(f"undone {did}: {restored} file(s) restored, {removed} removed")
    return 0


def _init(project: Path, source: Path | None) -> int:
    from cutout.init import InitError, init

    try:
        for line in init(project, source):
            print(line)
    except InitError as e:
        print(f"cutout init: {e}", file=sys.stderr)
        return 2
    _offer_spacy_model(project)
    return 0


def _offer_spacy_model(project: Path) -> None:
    """The spaCy model names are found with isn't a dependency (it isn't on PyPI): offer to download it."""
    import importlib.util
    import subprocess

    from cutout import config
    from cutout.detect.personal import install_hint

    cfg = config.load(project)
    model = cfg.detectors.spacy_model
    if "presidio" not in cfg.detectors.use or importlib.util.find_spec(model) is not None:
        return
    print(install_hint(model))
    if not sys.stdin.isatty():
        return
    if input(f"Download {model} now (several hundred MB)? [Y/n] ").strip().lower() not in ("", "y", "yes"):
        return
    try:
        ran = subprocess.run([sys.executable, "-m", "spacy", "download", model], timeout=1800).returncode
    except subprocess.TimeoutExpired:
        ran = 1
    if ran != 0:
        print(
            f"The download didn't finish. Where Cutout's environment has no pip (a uv tool or pipx install), "
            f"add it there first (`uv tool install --reinstall cutout-ai --with pip`), then run "
            f"`python -m spacy download {model}` with that environment's Python.",
            file=sys.stderr,
        )


def _prompts(args: argparse.Namespace) -> int:
    from cutout import config, prompts

    project, words = args.project, args.words
    if words == ["try"]:
        return _prompts_try(project, args.folder, args.repeats or 3, args.yes)
    if args.folder or args.repeats or args.yes:
        print("cutout prompts: --folder, --repeats and --yes go with `try`", file=sys.stderr)
        return 2
    try:
        if words[:1] == ["which"] and len(words) == 2:
            lines = prompts.which(words[1])
        elif words[:1] == ["export"] and len(words) <= 2:
            lines = prompts.export(words[1] if len(words) == 2 else None)
        elif not words:
            lines = prompts.describe(config.load(project))
        else:
            print(
                "cutout prompts: use `cutout prompts`, `which <model id>`, `export [folder]` or `try`",
                file=sys.stderr,
            )
            return 2
    except (config.ConfigError, OSError) as e:  # a prompt file it can't use, too
        print(f"cutout prompts: {e}", file=sys.stderr)
        return 2
    for line in lines:
        print(line)
    return 0


def _prompts_try(project: Path, folder: str | None, repeats: int, yes: bool) -> int:
    from cutout import config
    from cutout.trial import prompt_trial

    try:
        trial = prompt_trial.plan(project, folder, repeats)
        print(prompt_trial.estimate(trial))
        if not yes:
            if not sys.stdin.isatty():
                print("cutout prompts try: add --yes to run without being asked", file=sys.stderr)
                return 2
            if input("Go ahead? [y/N] ").strip().lower() not in ("y", "yes"):
                return 1
        reports = prompt_trial.run(trial, project)
    except (prompt_trial.TrialError, config.ConfigError, OSError) as e:
        print(f"cutout prompts try: {e}", file=sys.stderr)
        return 2
    print()
    print(prompt_trial.table(reports))
    print()
    print(prompt_trial.NOTE)
    return 0


def _launch(project: Path, args: list[str]) -> int:
    from cutout.launcher import LaunchError, launch

    try:
        return launch(project, args)
    except LaunchError as e:
        print(f"cutout: {e}", file=sys.stderr)
        return 2
