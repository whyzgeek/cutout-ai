"""The config: `cutout.toml`, user-owned. The hub only ever reads it (R3.3).

The user config lives at `$XDG_CONFIG_HOME/cutout/cutout.toml` (default `~/.config/cutout/cutout.toml`) and
holds everything: profiles, budgets, and defaults for every project.

A project may add `cutout.toml` at its root, but it can only restrict: narrow the allowed profiles and
choose a stricter mode. A project file can come with a cloned repo, so it can never add a route to the cloud
or loosen a rule (R4.3).

Anything wrong with either file makes the hub refuse to start, naming the file and the problem (fail closed,
R9.6). Unknown keys are errors too, so a misspelt rule can't be silently ignored."""

from __future__ import annotations

import os
import tomllib
from pathlib import Path
from typing import Any, Literal, TypeVar

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

FILE_NAME = "cutout.toml"
STATE_DIR = ".cutout"  # the project state the hub writes; never served to delegates


class ConfigError(Exception):
    """The config is missing or malformed. The message names the file and the problem."""


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Profile(_Strict):
    """A foreign harness profile: one route to the cloud (R4.1)."""

    harness: Literal["claude-code", "opencode", "api", "command"] = Field(
        description="api: no harness, the hub drives the model's API itself (R11.1); command: any ACP agent "
        "started from `command` (the test fake, for example)"
    )
    api: Literal["anthropic", "openai"] | None = Field(
        default=None,
        description="api: Anthropic's Messages API, or an OpenAI-compatible chat-completions API",
    )
    server_tools: list[Literal["web_search", "web_fetch"]] = Field(
        default_factory=list,
        description='api = "anthropic": Anthropic\'s own tools to allow; they run at Anthropic, not here',
    )
    command: list[str] | None = Field(default=None, min_length=1, description="command harness: its argv")
    isolation: Literal["container", "none"] = Field(
        default="container",
        description="none: runs as a local process with the user's own access (only `command` profiles, for "
        "tests, and only when set explicitly)",
    )
    model: str = Field(min_length=1)
    tier: str = Field(min_length=1, description="The user's own label, e.g. frontier or fast")
    providers: list[str] = Field(
        min_length=1, description="The model's host and any router or gateway in between (R2.13)"
    )
    auth_env: str = Field(
        pattern=r"^[A-Za-z_][A-Za-z0-9_]*$", description="Name of the variable holding the credential"
    )
    subscription: bool = False
    price_in: float | None = Field(default=None, ge=0, description="USD per million input tokens")
    price_out: float | None = Field(default=None, ge=0, description="USD per million output tokens")
    image: str | None = Field(default=None, description="Container image for this harness")
    helper_model: str | None = Field(
        default=None,
        description="claude-code: the small model Claude Code uses for its own helper work (titles, web page "
        "summaries, sub-agents), also accepted by the model check; without it, only `model` is",
    )
    base_url: str | None = Field(
        default=None,
        # https, or plain http on this machine's loopback; no credentials or query in it (it shows in configs)
        pattern=r"^(https://[^/?#@\s]+|http://(127\.0\.0\.1|localhost)(:\d+)?)(/[^?#\s]*)?$",
        description="opencode, api: the provider's API, e.g. https://openrouter.ai/api/v1",
    )

    @model_validator(mode="after")
    def _priced_or_subscription(self) -> Profile:
        if (self.harness == "command") != (self.command is not None):
            raise ValueError('`command` is set for, and only for, `harness = "command"`')
        if self.isolation == "none" and self.harness != "command":
            raise ValueError(
                f'a {self.harness} profile runs in a container: `isolation = "none"` is only for `command` '
                "profiles (tests)"
            )
        if (self.harness == "api") != (self.api is not None):
            raise ValueError('`api` is set for, and only for, `harness = "api"`')
        needs_url = self.harness == "opencode" or self.api == "openai"
        may_have_url = needs_url or self.api == "anthropic"
        if (needs_url and self.base_url is None) or (self.base_url is not None and not may_have_url):
            raise ValueError(
                '`base_url` is needed for `harness = "opencode"` and `api = "openai"`, and allowed only for '
                'those and `api = "anthropic"`'
            )
        if self.harness == "api" and self.subscription:
            raise ValueError(
                "a direct-API profile takes an API key: a subscription is used only through its own "
                "harness (R4.6)"
            )
        if self.server_tools and self.api != "anthropic":
            raise ValueError('`server_tools` are only for `api = "anthropic"`')
        if self.harness == "command" and self.isolation == "container" and self.image is None:
            raise ValueError("a `command` profile in a container needs its `image`")
        priced = self.price_in is not None or self.price_out is not None
        if self.subscription and priced:
            raise ValueError("a profile is either `subscription = true` or priced, not both")
        if not self.subscription and (self.price_in is None or self.price_out is None):
            raise ValueError("a profile needs `price_in` and `price_out`, or `subscription = true`")
        return self


Mode = Literal["local-only", "ask", "auto"]
_PERMISSIVENESS: dict[Mode, int] = {"local-only": 0, "ask": 1, "auto": 2}
DefaultClass = Literal["normal", "sensitive"]
Prefer = Literal["speed", "local", "cloud"]
_LOCALNESS: dict[str, int] = {"cloud": 0, "speed": 1, "local": 2}  # a project may only move toward local


class ProjectSection(_Strict):
    mode: Mode = Field(
        default="ask", description="local-only: no cloud; ask: the user approves each delegation; auto (R2.7)"
    )
    profiles: list[str] | None = Field(
        default=None, description="The profiles this project may use; all when unset (R4.3)"
    )
    default_class: DefaultClass = Field(default="normal", description="The class of unflagged content (R3.9)")
    prefer: Prefer = Field(
        default="speed",
        description="How the driver chooses between local work and the cloud (R11.3): speed, whichever is "
        "quicker; local, the cloud only when the local model can't do it well; cloud, whenever the rules "
        "allow",
    )


class ProjectRestrictions(_Strict):
    """What a project's own `cutout.toml` may set: only ways to restrict the user config."""

    mode: Mode | None = Field(default=None, description="Applies only when stricter than the user config's")
    profiles: list[str] | None = Field(
        default=None, description="Narrows the user config's allowed profiles; it can't widen them"
    )
    default_class: DefaultClass | None = Field(default=None, description="Applies only when stricter")
    prefer: Prefer | None = Field(default=None, description="Applies only when it keeps more work local")


class ProjectRules(_Strict):
    """Path rules a project may add: raises only."""

    secret: list[str] = Field(default_factory=list, description="Paths and globs that are `secret`")
    sensitive: list[str] = Field(default_factory=list, description="Paths and globs that are `sensitive`")


class RulesSection(ProjectRules):
    """The user's path rules. Only the user can lower a class: `normal` drops what the detectors and the
    built-in rules found, before the `secret` and `sensitive` rules apply (R3.2, R3.10)."""

    normal: list[str] = Field(default_factory=list, description="Lowers detector and built-in classes")


DetectorName = Literal["detect-secrets", "presidio"]


class DetectorsSection(_Strict):
    """Which detectors build the sensitivity map (D20)."""

    use: list[DetectorName] = Field(
        default_factory=lambda: list[DetectorName](["detect-secrets", "presidio"])
    )
    spacy_model: str = Field(default="en_core_web_lg", description="The spaCy model Presidio uses for names")


class ProjectConfig(_Strict):
    project: ProjectRestrictions = ProjectRestrictions()
    rules: ProjectRules = ProjectRules()


class Budget(_Strict):
    """Money for priced profiles; turns and wall time for subscriptions (R4.4)."""

    usd: float | None = Field(default=None, gt=0)
    turns: int | None = Field(default=None, gt=0)
    seconds: float | None = Field(default=None, gt=0)


class BudgetsSection(_Strict):
    """Per task, per day (all profiles together) and per profile per day."""

    task: Budget | None = None
    day: Budget | None = None
    profiles: dict[str, Budget] = Field(default_factory=dict)


class DriverSection(_Strict):
    """The driver harness: its dedicated OpenCode config, and which of its providers are local (R9.7)."""

    config_dir: Path = Field(description="The dedicated OpenCode config folder (OPENCODE_CONFIG_DIR)")
    local_providers: list[str] = Field(min_length=1, description="OpenCode provider ids that run locally")
    plugin_tools: list[str] = Field(
        default_factory=list,
        description="The driver's plugin tools a delegate may be offered (it runs them through the driver)",
    )


class SandboxSection(_Strict):
    """The local sandbox for proxied commands (architecture §5.2)."""

    bwrap: str = Field(default="bwrap", description="The bubblewrap program")
    toolchains: list[Path] = Field(
        default_factory=list, description="Extra read-only paths commands need, e.g. a toolchain in your home"
    )
    max_timeout: float = Field(default=600, gt=0, description="The longest a command may run, in seconds")


class DelegatesSection(_Strict):
    turn_timeout: float = Field(
        default=3600,
        gt=0,
        description="Seconds for one delegate turn, not counting time waiting for the user",
    )
    hold_timeout: float = Field(
        default=86400,
        gt=0,
        description="Seconds a delegate's call waits for the user's answer before it is refused",
    )
    idle_timeout: float = Field(
        default=1800,
        gt=0,
        description="Seconds a done delegation keeps its session open for a `reply` (R6.4)",
    )
    keep_transcripts: bool = Field(
        default=False,
        description="Keep each delegate's own transcript next to its log (the prompts and the harness's raw "
        "messages, tool results included: what its model saw), for audits and the evaluation. Claude Code "
        "only",
    )
    docker: list[str] = Field(
        default=["docker"],
        min_length=1,
        description='How to run the docker CLI, e.g. ["sg", "docker", "-c"] (a wrapper ending in -c gets the '
        "whole command as one string)",
    )
    container_memory: str = Field(default="4g", description="Memory limit of each delegate container")
    container_pids: int = Field(default=1024, gt=0, description="Process limit of each delegate container")


class Config(_Strict):
    driver: DriverSection
    delegates: DelegatesSection = DelegatesSection()
    sandbox: SandboxSection = SandboxSection()
    profiles: dict[str, Profile] = Field(default_factory=dict)
    project: ProjectSection = ProjectSection()
    budgets: BudgetsSection = BudgetsSection()
    rules: RulesSection = RulesSection()
    detectors: DetectorsSection = DetectorsSection()

    @model_validator(mode="after")
    def _references(self) -> Config:
        for pid in self.project.profiles or []:
            if pid not in self.profiles:
                raise ValueError(f"project.profiles names {pid!r}, which is not a profile")
        for pid, budget in self.budgets.profiles.items():
            profile = self.profiles.get(pid)
            if profile is None:
                raise ValueError(f"budgets.profiles.{pid} is for a profile that doesn't exist")
            if profile.subscription and budget.usd is not None:
                raise ValueError(
                    f"budgets.profiles.{pid}: a subscription profile has turns and seconds, not usd"
                )
            if not profile.subscription and (budget.turns is not None or budget.seconds is not None):
                raise ValueError(f"budgets.profiles.{pid}: a priced profile has usd, not turns or seconds")
        return self

    def allowed_profiles(self) -> dict[str, Profile]:
        """The profiles this project may use: none in local-only mode (R2.7, R4.3)."""
        if self.project.mode == "local-only":
            return {}
        allowed = self.project.profiles
        return {pid: p for pid, p in self.profiles.items() if allowed is None or pid in allowed}


def ensure_state(project: Path) -> Path:
    """The project state folder, hidden from git: it holds the mapping store, whose real values must never be
    committed by accident."""
    state = project / STATE_DIR
    state.mkdir(exist_ok=True)
    ignore = state / ".gitignore"
    if not ignore.exists():
        ignore.write_text("# Cutout's project state: never commit it (it holds real values).\n*\n")
    return state


def user_config_path() -> Path:
    base = os.environ.get("XDG_CONFIG_HOME") or str(Path.home() / ".config")
    return Path(base) / "cutout" / FILE_NAME


def load(project: Path) -> Config:
    """The user config, restricted by the project's. Raises ConfigError naming the file and the problem."""
    user_path, project_path = user_config_path(), project / FILE_NAME
    if not user_path.is_file():
        raise ConfigError(f"no user config at {user_path}")
    user = _validate(Config, user_path)
    if not project_path.is_file():
        return user
    project_cfg = _validate(ProjectConfig, project_path)
    restrict = project_cfg.project
    unknown = [pid for pid in restrict.profiles or [] if pid not in user.profiles]
    if unknown:
        raise ConfigError(
            f"{project_path}: project.profiles names {unknown}, not profiles in the user config"
        )
    section = user.project
    if restrict.mode is not None and _PERMISSIVENESS[restrict.mode] < _PERMISSIVENESS[section.mode]:
        section = section.model_copy(update={"mode": restrict.mode})
    if restrict.profiles is not None:
        narrowed = [pid for pid in restrict.profiles if section.profiles is None or pid in section.profiles]
        section = section.model_copy(update={"profiles": narrowed})
    if restrict.default_class == "sensitive":
        section = section.model_copy(update={"default_class": "sensitive"})
    if restrict.prefer is not None and _LOCALNESS[restrict.prefer] > _LOCALNESS[section.prefer]:
        section = section.model_copy(update={"prefer": restrict.prefer})
    added = project_cfg.rules
    rules = user.rules.model_copy(
        update={
            "secret": user.rules.secret + added.secret,
            "sensitive": user.rules.sensitive + added.sensitive,
        }
    )
    return user.model_copy(update={"project": section, "rules": rules})


_M = TypeVar("_M", bound=BaseModel)


def _validate(model: type[_M], path: Path) -> _M:
    try:
        return model.model_validate(_read(path))
    except ValidationError as e:
        problems = []
        for err in e.errors():
            where = ".".join(str(part) for part in err["loc"]) or "config"
            msg = err["msg"]
            if model is ProjectConfig and err["type"] == "extra_forbidden":
                msg = "a project config can only restrict, with [project] mode and profiles"
            problems.append(f"{path}: {where}: {msg}")
        raise ConfigError("malformed config:\n  " + "\n  ".join(problems)) from None


def _read(path: Path) -> dict[str, Any]:
    try:
        with path.open("rb") as f:
            return tomllib.load(f)
    except tomllib.TOMLDecodeError as e:
        raise ConfigError(f"{path}: not valid TOML: {e}") from None
    except OSError as e:
        raise ConfigError(f"{path}: can't read it: {e.strerror}") from None
