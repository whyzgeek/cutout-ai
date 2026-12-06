"""The driver config check: the driver harness must have no way to use a cloud model (R9.7).

The driver harness is OpenCode on a dedicated config folder (OPENCODE_CONFIG_DIR, which replaces the
user's global config). The M0 spike showed that only an `enabled_providers` allowlist keeps out OpenCode's
built-in free cloud provider and any provider a project's own `opencode.json` adds. So the check asks for
that allowlist with local providers only. It also refuses any cloud provider defined there, and any model
reference that isn't on a local provider: at the top level, or on an agent in the config or in agent files.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterator, Mapping
from pathlib import Path
from typing import Any

from cutout.config import ConfigError, DriverSection

CONFIG_NAMES = ("opencode.json", "opencode.jsonc")
AGENT_FOLDERS = ("agents", "agent", "modes", "mode", "commands", "command")  # current and older names
AGENT_TABLES = ("agents", "agent", "mode", "commands", "command")
MERGING = ("OPENCODE_CONFIG", "OPENCODE_CONFIG_CONTENT")  # merge another config in (M0 check 3)
PROVIDER_TABLES = ("providers", "provider")


def check(driver: DriverSection, env: Mapping[str, str]) -> None:
    """Raise ConfigError naming every way the driver harness can reach a cloud model.

    `env` is the hub's environment, which OpenCode passes on to the MCP servers it starts: it shows which
    config the running driver harness uses.
    """
    _check_env(driver, env)
    local = set(driver.local_providers)
    paths = [driver.config_dir / name for name in CONFIG_NAMES if (driver.config_dir / name).is_file()]
    if not paths:
        raise ConfigError(f"{driver.config_dir}: no opencode.json or opencode.jsonc (the driver config)")
    problems: list[str] = []
    for path in paths:
        problems += [f"{path}: {p}" for p in _config_problems(read_jsonc(path), local)]
    for folder in AGENT_FOLDERS:
        for path in sorted((driver.config_dir / folder).rglob("*.md")):
            model = _frontmatter_model(path)
            if model is not None and _provider(model) not in local:
                problems.append(f"{path}: model: {_show(model)!r} is not on a local provider")
    if problems:
        raise ConfigError(
            "the driver config can reach a cloud model (local providers: "
            f"{sorted(local)}):\n  " + "\n  ".join(problems)
        )


def _check_env(driver: DriverSection, env: Mapping[str, str]) -> None:
    expected = driver.config_dir.resolve()
    actual = env.get("OPENCODE_CONFIG_DIR")
    if not actual:
        raise ConfigError(
            f"OPENCODE_CONFIG_DIR is unset: the hub must be started by the driver harness on its dedicated "
            f"config ({expected})"
        )
    if Path(actual).resolve() != expected:
        raise ConfigError(f"OPENCODE_CONFIG_DIR is {actual}, not the driver config {expected}")
    for name in MERGING:
        if env.get(name):
            raise ConfigError(f"{name} is set: it merges another config into the driver's")


def _config_problems(config: dict[str, Any], local: set[str]) -> Iterator[str]:
    enabled = config.get("enabled_providers")
    if not isinstance(enabled, list):
        yield "no `enabled_providers` allowlist, so OpenCode's built-in cloud provider stays on"
    else:
        yield from (f"enabled_providers: {p!r} is not local" for p in enabled if p not in local)
    for table in PROVIDER_TABLES:
        yield from (f"{table}.{p}: {p!r} is not local" for p in _table(config, table) if p not in local)
    for key in ("model", "small_model"):
        if key in config and _provider(config[key]) not in local:
            yield f"{key}: {_show(config[key])!r} is not on a local provider"
    for table in AGENT_TABLES:
        for name, agent in _table(config, table).items():
            model = agent.get("model") if isinstance(agent, dict) else None
            if model is not None and _provider(model) not in local:
                yield f"{table}.{name}.model: {_show(model)!r} is not on a local provider"


def _table(config: dict[str, Any], key: str) -> dict[str, Any]:
    value = config.get(key)
    return value if isinstance(value, dict) else {}


def _provider(model: Any) -> str | None:
    """The provider of a model reference: "provider/model[#variant]" or {providerID, model}."""
    if isinstance(model, dict):
        provider = model.get("providerID")
        return provider if isinstance(provider, str) else None
    if isinstance(model, str) and "/" in model:
        return model.split("/", 1)[0]
    return None  # unreadable: never counts as local


def _show(model: Any) -> str:
    if isinstance(model, dict):
        return f"{model.get('providerID')}/{model.get('model')}"
    return str(model)


_MODEL_LINE = re.compile(r"^model:\s*(.*?)\s*$")


def _frontmatter_model(path: Path) -> str | None:
    try:
        lines = path.read_text().splitlines()
    except (OSError, ValueError) as e:
        raise ConfigError(f"{path}: can't read it: {e}") from None
    if not lines or lines[0].strip() != "---":
        return None
    for line in lines[1:]:
        if line.strip() == "---":
            break
        match = _MODEL_LINE.match(line)
        if match:
            return match.group(1).strip("'\"")
    return None


def driver_config(driver: DriverSection) -> dict[str, Any]:
    """The driver's OpenCode config, or {} before `cutout init` wrote one. Raises ConfigError if malformed."""
    path = config_file(Path(driver.config_dir).expanduser())
    return read_jsonc(path) if path.exists() else {}


def config_file(folder: Path) -> Path:
    """The OpenCode config in a folder: `opencode.jsonc` if there is one, else `opencode.json`."""
    jsonc = folder / "opencode.jsonc"
    return jsonc if jsonc.exists() else folder / "opencode.json"


def providers_in(config: dict[str, Any]) -> dict[str, Any]:
    """An OpenCode config's provider definitions, by name (2.4.2 says `providers`, older ones `provider`)."""
    found: Any = next((config[t] for t in PROVIDER_TABLES if config.get(t)), {})
    return found if isinstance(found, dict) else {}


def base_url(provider: dict[str, Any]) -> str:
    """Where a provider definition sends requests (`settings`, or the older `options`)."""
    return str((provider.get("settings") or provider.get("options") or {}).get("baseURL", ""))


def read_jsonc(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(_strip_jsonc(path.read_text()))
    except (OSError, ValueError) as e:
        raise ConfigError(f"{path}: not valid JSON: {e}") from None
    if not isinstance(data, dict):
        raise ConfigError(f"{path}: not a JSON object")
    return data


def _strip_jsonc(text: str) -> str:
    """Drop JSONC comments and trailing commas, leaving strings alone."""
    out: list[str] = []
    i, n = 0, len(text)
    while i < n:
        c = text[i]
        if c == '"':
            j = i + 1
            while j < n and text[j] != '"':
                j += 2 if text[j] == "\\" else 1
            out.append(text[i : j + 1])
            i = j + 1
        elif text.startswith("//", i):
            while i < n and text[i] != "\n":
                i += 1
        elif text.startswith("/*", i):
            end = text.find("*/", i + 2)
            i = n if end < 0 else end + 2
        elif c == ",":
            j = i + 1
            while j < n and text[j].isspace():
                j += 1
            if j < n and text[j] in "}]":
                i += 1  # a trailing comma
            else:
                out.append(c)
                i += 1
        else:
            out.append(c)
            i += 1
    return "".join(out)
