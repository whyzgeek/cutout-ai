"""`cutout doctor`: check, without changing anything, that everything Cutout needs is in place, and say how to
fix each thing that isn't. One line per check: `ok`, or `FIX` with the problem and what to do. A credential is
checked by its variable's name; its value is never shown.
"""

from __future__ import annotations

import asyncio
import importlib.util
import os
import shutil
import subprocess
import urllib.request
from collections.abc import Iterator
from pathlib import Path

from cutout import config, driver_check, prompts
from cutout.delegates import images
from cutout.delegates.container import docker_run
from cutout.driver_check import base_url, config_file, providers_in, read_jsonc
from cutout.launcher import environment, opencode
from cutout.selftest import SelfTest

CHECK_TIMEOUT = 20.0
EGRESS_TIMEOUT = 180.0  # the isolation probe in a container, no model
TOOLCHAINS = (
    ".local/node",
    ".nvm",
    ".cargo",
    ".rustup",
    "go",
    ".pyenv",
    ".local/share/uv",
    ".sdkman",
    ".bun",
)

Line = tuple[bool, str, str]  # ok, what, detail (or the problem and how to fix it)


def checks(project: Path) -> Iterator[Line]:
    try:
        cfg = config.load(project)
    except config.ConfigError as e:
        yield False, "user config", f"{e} (write ~/.config/cutout/cutout.toml; see the README)"
        return
    yield True, "user config", "parsed"
    yield from _driver(cfg)
    yield from _prompts(cfg)
    yield from _opencode()
    container = {
        pid: p for pid, p in cfg.profiles.items() if p.isolation == "container" and p.harness != "api"
    }
    if container:
        yield from _docker(cfg, container, project)
    yield from _bwrap(cfg)
    for pid, p in sorted(cfg.profiles.items()):
        if p.auth_env in os.environ:
            yield True, f"credential {p.auth_env}", f"set (profile {pid})"
        else:
            yield False, f"credential {p.auth_env}", f"not set (profile {pid}): export {p.auth_env}=... first"
    if "presidio" in cfg.detectors.use:
        found = importlib.util.find_spec(cfg.detectors.spacy_model) is not None
        how = f"install it in Cutout's environment: python -m spacy download {cfg.detectors.spacy_model}"
        yield found, f"spaCy model {cfg.detectors.spacy_model}", "installed" if found else how
    yield from _toolchains(cfg)


def _driver(cfg: config.Config) -> Iterator[Line]:
    try:
        driver_check.check(cfg.driver, environment(cfg))
    except config.ConfigError as e:
        yield False, "driver config", f"{e} (run `cutout init`)"
        return
    yield True, "driver config", f"{cfg.driver.config_dir}: local models only"
    folder = Path(cfg.driver.config_dir).expanduser()
    found = config_file(folder)
    providers = providers_in(read_jsonc(found)) if found.exists() else {}
    for name in cfg.driver.local_providers:
        url = base_url(providers.get(name) or {}).rstrip("/")
        try:
            with urllib.request.urlopen(f"{url}/models", timeout=CHECK_TIMEOUT) as r:
                ok = r.status == 200
        except Exception:
            ok = False
        yield ok, f"local model server {name}", url if ok else f"{url or 'no URL'} doesn't answer: start it"


def _prompts(cfg: config.Config) -> Iterator[Line]:
    """The user's prompt files load for every model Cutout runs, and the driver config runs the `cutout` agent
    with the driver model's current role and skill."""
    try:
        driver = prompts.for_driver(cfg)
        profiles = prompts.for_profiles(cfg)
    except config.ConfigError as e:
        yield False, "prompts", f"{e} (`cutout prompts which <model id>` shows what each model gets)"
        return
    folders = [f"driver: {driver.folder or 'none'}"]
    folders += [f"{pid}: {p.folder or 'none'}" for pid, p in sorted(profiles.items())]
    yield True, "prompts", f"readable; your folders {', '.join(folders)} ({prompts.user_dir()})"
    try:
        installed = driver_check.driver_config(cfg.driver)
    except config.ConfigError:
        return  # the driver config check reports it
    agent = (installed.get("agents") or {}).get("cutout") or {}
    skill = Path(cfg.driver.config_dir).expanduser() / "skills" / "cutout" / "SKILL.md"
    current = (
        installed.get("default_agent") == "cutout"
        and agent.get("system") == driver.text("driver-role.md")
        and skill.is_file()
        and skill.read_text().strip() == driver.text("driver-skill.md")
    )
    how = "the driver config doesn't run the current driver-role.md and driver-skill.md: run `cutout init`"
    yield current, "driver role and skill", "current" if current else how


def _opencode() -> Iterator[Line]:
    try:
        binary = opencode()
        version = subprocess.run([binary, "--version"], capture_output=True, text=True, timeout=CHECK_TIMEOUT)
        yield True, "OpenCode", version.stdout.strip() or binary
    except Exception as e:
        yield False, "OpenCode", f"{e}"


def _docker(cfg: config.Config, profiles: dict[str, config.Profile], project: Path) -> Iterator[Line]:
    docker = cfg.delegates.docker
    if docker_run(docker, ["version", "--format", "{{.Server.Version}}"]).returncode != 0:
        yield False, "Docker", f"`{' '.join(docker)}` doesn't work: start Docker, or set [delegates] docker"
        return
    yield True, "Docker", "works"
    built: dict[str, bool] = {}
    for image in sorted({p.image or images.tag(p.harness) for p in profiles.values()}):
        built[image] = images.present(docker, image)
        harness = image.split(":")[0].removeprefix("cutout-")
        how = f"build it: cutout images build {harness}"
        yield built[image], f"image {image}", "built" if built[image] else how
    for pid, p in sorted(profiles.items()):
        if built[p.image or images.tag(p.harness)]:
            yield _egress(cfg, project, pid, p)


def _egress(cfg: config.Config, project: Path, pid: str, p: config.Profile) -> Line:
    """The container reaches nothing but the internet, and that only through the egress proxy (R9.2)."""
    try:
        checks = asyncio.run(asyncio.wait_for(SelfTest(cfg, project).isolation(pid, p), EGRESS_TIMEOUT))
    except Exception as e:
        return False, f"egress (profile {pid})", f"the probe didn't run: {type(e).__name__}: {e}"
    what = f"egress (profile {pid})"
    failed = [c.name for c in checks if not c.ok and c.name != "credential by name"]  # its own line
    if failed:
        return False, what, f"{'; '.join(failed)}: run `cutout selftest {pid}` for details"
    return True, what, "only the internet, through the proxy; host, LAN and metadata refused"


def _bwrap(cfg: config.Config) -> Iterator[Line]:
    bwrap = shutil.which(cfg.sandbox.bwrap)
    if bwrap is None:
        yield (
            False,
            "bwrap",
            f"{cfg.sandbox.bwrap} isn't installed: proxied commands can't run (install bubblewrap)",
        )
        return
    try:
        ran = subprocess.run(
            [bwrap, "--ro-bind", "/", "/", "--unshare-all", "true"],
            capture_output=True,
            timeout=CHECK_TIMEOUT,
        )
        ok = ran.returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        ok = False
    yield ok, "bwrap", "works" if ok else "doesn't run here (unprivileged user namespaces may be off)"


def _toolchains(cfg: config.Config) -> Iterator[Line]:
    listed = {Path(t).expanduser().resolve() for t in cfg.sandbox.toolchains}
    for rel in TOOLCHAINS:
        path = Path.home() / rel
        if path.is_dir():
            ok = path.resolve() in listed
            how = f'add it to [sandbox] toolchains = ["{path}"] if delegates\' commands need it'
            yield ok, f"toolchain {path}", "listed for the sandbox" if ok else how


def run(project: Path) -> int:
    problems = 0
    for ok, what, detail in checks(project):
        print(f"{'ok ' if ok else 'FIX'}  {what}: {detail}")
        problems += not ok
    print(f"{problems} thing(s) to fix" if problems else "all good")
    return 1 if problems else 0
