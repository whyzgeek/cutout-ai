"""The texts the models read, from files a person can review and change (prompts/README.md says how).

Shipped texts are in `prompts/` next to this module. The user's own versions are in `<user config>/prompts/`:
a file at its top replaces the shipped one for every model, and `models.toml` gives a model a folder whose
files come first. A file of `## sections` is replaced section by section. All of it is read and checked once,
when a `Prompts` is loaded, so a mistake stops the hub at start, not in the middle of a task.
"""

from __future__ import annotations

import fnmatch
import re
import shutil
import tomllib
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from cutout import config
from cutout.driver_check import driver_config, providers_in

SHIPPED = Path(__file__).parent / "prompts"
NOTES = re.compile(r"<!--.*?-->", re.DOTALL)
PLACEHOLDER = re.compile(r"\{([a-z_]+)\}")
HEADING = re.compile(r"^## (\S+)[ \t]*\n", re.MULTILINE)
FOLDER = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")


@dataclass(frozen=True)
class Kind:
    """What the code fills in a text, and whether the file is one text or `## sections` of texts."""

    placeholders: frozenset[str] = frozenset()
    sectioned: bool = False


FILES: dict[str, Kind] = {
    "driver-role.md": Kind(),
    "driver-skill.md": Kind(),
    "hub-instructions.md": Kind(frozenset({"prefer", "meaning"})),
    "preferences.md": Kind(sectioned=True),
    "hub-tools.md": Kind(frozenset({"max_wait"}), sectioned=True),
    "delegate-preamble.md": Kind(frozenset({"write", "read"})),
    "delegate-tools.md": Kind(sectioned=True),
}


class PromptError(config.ConfigError):
    """A prompt file Cutout can't use; the message names the file and the problem."""


def user_dir() -> Path:
    return config.user_config_path().parent / "prompts"


@dataclass(frozen=True)
class Rule:
    match: str
    use: str


def rules(folder: Path | None = None) -> list[Rule]:
    """The user's models.toml: model id patterns and the folder each gets, first match first."""
    folder = folder or user_dir()
    path = folder / "models.toml"
    if not path.exists():
        return []
    try:
        data = tomllib.loads(path.read_text())
    except (OSError, tomllib.TOMLDecodeError) as e:
        raise PromptError(f"{path}: {e}") from None
    found: list[Rule] = []
    for i, entry in enumerate(data.pop("model", [])):
        where = f"{path}: [[model]] number {i + 1}"
        if not isinstance(entry, dict) or set(entry) != {"match", "use"}:
            raise PromptError(f"{where}: it needs exactly `match` (a model id pattern) and `use` (a folder)")
        match, use = entry["match"], entry["use"]
        if not isinstance(match, str) or not match or not isinstance(use, str) or not FOLDER.match(use):
            raise PromptError(f'{where}: `match` must be a pattern and `use` a folder name, such as "qwen"')
        if not (folder / use).is_dir():
            raise PromptError(f"{where}: there is no folder {folder / use}")
        found.append(Rule(match, use))
    if data:
        raise PromptError(f"{path}: unknown keys {sorted(data)}; it holds only [[model]] entries")
    return found


def folder_for(ids: Iterable[str], folder: Path | None = None) -> str | None:
    """The user's folder for a model known by these ids (first matching rule), or None."""
    ids = [i for i in ids if i]
    return next((r.use for r in rules(folder) if any(fnmatch.fnmatchcase(i, r.match) for i in ids)), None)


@dataclass(frozen=True)
class Source:
    """One file's text as the model sees it, and where each part of it comes from."""

    parts: dict[str, str]  # "" -> the text, or section name -> its text (a file of sections)
    origin: dict[str, Path | None]  # the same keys -> the user's file it came from (None: shipped)


@dataclass(frozen=True)
class Prompts:
    """Every text for one model, read and checked."""

    folder: str | None  # the user's folder this model gets, if any
    sources: dict[str, Source] = field(default_factory=dict)

    @classmethod
    def load(cls, ids: Iterable[str | None], user: Path | None = None) -> Prompts:
        user = user or user_dir()
        folder = folder_for([i for i in ids if i], user)
        layers = ([user / folder] if folder else []) + [user]
        return cls(folder, {name: _source(name, layers) for name in FILES})

    def text(self, name: str, **values: str) -> str:
        return _fill(self.sources[name].parts[""], values)

    def sections(self, name: str, **values: str) -> dict[str, str]:
        return {k: _fill(v, values) for k, v in self.sources[name].parts.items()}


def for_driver(cfg: config.Config) -> Prompts:
    return Prompts.load(driver_ids(cfg.driver))


def for_profiles(cfg: config.Config) -> dict[str, Prompts]:
    """Each profile's texts, by its model."""
    return {pid: Prompts.load([p.model]) for pid, p in cfg.profiles.items()}


def _source(name: str, layers: list[Path]) -> Source:
    kind = FILES[name]
    shipped = _parse(SHIPPED / name, kind.sectioned)
    parts, origin = dict(shipped), dict.fromkeys(shipped, None)
    for layer in reversed(layers):  # the shipped text, then the top of the user's folder, then the model's
        path = layer / name
        if not path.is_file():
            continue
        found = _parse(path, kind.sectioned)
        if kind.sectioned and not found:
            raise PromptError(f"{path}: no `## name` sections; its sections are {', '.join(shipped)}")
        if unknown := sorted(set(found) - set(shipped)):
            raise PromptError(f"{path}: no such section {', '.join(unknown)}: it has {', '.join(shipped)}")
        parts.update(found)
        origin.update(dict.fromkeys(found, path))
    for key, text in parts.items():
        if unknown := sorted(set(PLACEHOLDER.findall(text)) - kind.placeholders):
            where = origin[key] or SHIPPED / name
            allowed = ", ".join(f"{{{p}}}" for p in sorted(kind.placeholders)) or "none"
            named = ", ".join(f"{{{u}}}" for u in unknown)
            raise PromptError(f"{where}: unknown placeholder {named} (it may use: {allowed})")
    return Source(parts, origin)


def _parse(path: Path, sectioned: bool) -> dict[str, str]:
    """A file as the model sees it: notes removed; "" -> the text, or one entry per `## section`."""
    try:
        text = re.sub(r"\n{3,}", "\n\n", NOTES.sub("", path.read_text()))  # a note leaves no gap
    except (OSError, UnicodeDecodeError) as e:
        raise PromptError(f"{path}: {e}") from None
    if not sectioned:
        return {"": text.strip()}
    parts = HEADING.split(text)[1:]  # what comes before the first section is a note for people
    return {k: v.strip() for k, v in zip(parts[::2], parts[1::2], strict=True)}


def _fill(text: str, values: dict[str, str]) -> str:
    return PLACEHOLDER.sub(lambda m: values[m.group(1)] if m.group(1) in values else m.group(0), text)


# ---------------------------------------------------------------- the models' ids
def driver_ids(driver: config.DriverSection) -> tuple[str, ...]:
    """The driver's model, as its OpenCode config names it (`provider/model`), and that model's `modelID`."""
    try:
        return opencode_ids(driver_config(driver))
    except config.ConfigError:  # the driver check reports it
        return ()


def opencode_ids(data: dict[str, Any]) -> tuple[str, ...]:
    model = str(data.get("model") or "")
    if not model:
        return ()
    provider, _, name = model.partition("/")
    models = (providers_in(data).get(provider) or {}).get("models") or {}
    entry = models.get(name) if isinstance(models, dict) else None
    model_id = (entry.get("modelID") or entry.get("id")) if isinstance(entry, dict) else None
    return (model, str(model_id)) if model_id and model_id != model else (model,)


# ---------------------------------------------------------------- `cutout prompts`
def describe(cfg: config.Config) -> list[str]:
    """Each model Cutout runs, its ids, and the user's folder it gets."""
    user = user_dir()
    lines = [f"your prompts: {user}{'' if user.is_dir() else ' (none yet: `cutout prompts export`)'}"]
    rows = [("driver", driver_ids(cfg.driver))]
    rows += [(f"profile {pid}", (p.model,)) for pid, p in sorted(cfg.profiles.items())]
    for who, ids in rows:
        folder = folder_for(ids, user)
        gets = f"folder {folder}" if folder else "no folder: your top-level files, then the shipped ones"
        if not user.is_dir():
            gets = "the shipped texts"
        lines.append(f"{who}: {' / '.join(ids) or 'no model set'} -> {gets}")
    return lines


def which(model: str) -> list[str]:
    """Where each text comes from for this model id."""
    p = Prompts.load([model])
    lines = [f"{model} -> {'folder ' + p.folder if p.folder else 'no folder'}"]
    for name, source in p.sources.items():
        mine: dict[Path, list[str]] = {}
        for key, path in source.origin.items():
            if path is not None:
                mine.setdefault(path, []).append(key)
        if not mine:
            lines.append(f"{name}: shipped")
        for path, keys in mine.items():
            named = [k for k in keys if k]
            lines.append(f"{name}: {path}" + (f" ({', '.join(named)})" if named else ""))
    return lines


def export(folder: str | None) -> list[str]:
    """Copy the shipped texts into the user's prompts folder (or a model folder in it); never overwrites."""
    if folder is not None and not FOLDER.match(folder):
        raise PromptError(f"{folder!r} isn't a folder name: use letters, digits, '.', '_' or '-'")
    user = user_dir()
    target = user / folder if folder else user
    target.mkdir(parents=True, exist_ok=True)
    lines = []
    for name in [*FILES, "README.md"]:
        if (target / name).exists():
            lines.append(f"kept your {target / name}")
        else:
            shutil.copyfile(SHIPPED / name, target / name)
            lines.append(f"copied {target / name}")
    if folder:
        lines.append(
            f'next: in {user / "models.toml"}, add [[model]] match = "<model id pattern>" use = "{folder}" '
            "(`cutout prompts` lists the ids), and delete the files you don't change"
        )
    return lines
