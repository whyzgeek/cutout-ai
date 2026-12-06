"""`cutout init`: write the OpenCode config the driver runs on (architecture §5.4), in its own folder.

From the user's everyday OpenCode config it copies only the providers named in `[driver] local_providers`,
and refuses any that isn't on this machine or the local network, or that has a key written out instead of an
`{env:...}` (or `{file:...}`) reference. It adds the hub as an MCP server
(`codemode: false`, so approval prompts name the hub's tool; a long execution timeout, for held calls), `ask`
permissions for the hub's approve, undo, restore and run_offline, and the `cutout` agent as the default: its
system prompt (prompts/driver-role.md) makes the model the driver that delegates the work, not the one who
does it. It installs the thin plugin and the driver skill (prompts/driver-skill.md) in the folder; both texts
are the driver model's own versions when the user has some (see prompts.py) (OpenCode 2.4.2 loads plugins from
`<config>/plugins/` and skills from folders the config's `skills` lists). Running it again updates what it
owns and keeps everything else. The everyday config is only read.
"""

from __future__ import annotations

import ipaddress
import json
import os
import re
import shutil
import sys
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from cutout import config
from cutout.driver_check import base_url, config_file, providers_in, read_jsonc
from cutout.private import write_private
from cutout.prompts import PromptError, Prompts, opencode_ids

HERE = Path(__file__).parent
PLUGIN = HERE / "plugin" / "cutout" / "index.ts"
ASKED = ("cutout_approve", "cutout_undo", "cutout_restore", "cutout_run_offline")
EXECUTION_TIMEOUT_MS = 4_200_000  # a held `wait` or `approve` can last over an hour (M0 check 4)
CREDENTIAL = re.compile(r"key|token|secret|password|authorization", re.IGNORECASE)  # a field's name
REFERENCE = re.compile(r"\{(?:env|file):[^}]+\}")  # OpenCode reads the value when it starts


class InitError(RuntimeError):
    """`cutout init` can't go ahead; the message says why and what to do."""


def everyday_config() -> Path:
    """The user's everyday OpenCode config file."""
    return config_file(Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "opencode")


def init(project: Path, source: Path | None) -> list[str]:
    """Write or update the driver config; returns what was done, one line each."""
    try:
        driver = config.load(project).driver
    except config.ConfigError as e:
        raise InitError(
            f"{e}\nThe user config needs a [driver] section first, for example:\n"
            '[driver]\nconfig_dir = "~/.config/cutout/driver"\n'
            'local_providers = ["<your local provider\'s name>"]'
        ) from None
    source = source or everyday_config()
    try:
        everyday = read_jsonc(source)
    except (OSError, ValueError) as e:
        raise InitError(f"can't read the OpenCode config {source}: {e}") from None
    known = providers_in(everyday)
    providers: dict[str, Any] = {}
    for name in driver.local_providers:
        if name not in known:
            raise InitError(f"provider {name!r} isn't in {source}: name the local providers it defines")
        url = base_url(known[name])
        if not _local(url):
            raise InitError(
                f"provider {name!r} isn't local ({url or 'no baseURL'}): only local providers may drive"
            )
        if (field := _written_key(known[name])) is not None:
            raise InitError(
                f"provider {name!r} has its {field} written out in {source}: use a reference such as "
                '"{env:LOCAL_MODEL_KEY}" there instead, so the driver config never holds the value'
            )
        providers[name] = known[name]
    folder = Path(driver.config_dir).expanduser()
    target = folder / "opencode.json"
    current = read_jsonc(target) if target.exists() else {}
    current.setdefault("$schema", "https://opencode.ai/config.json")
    current["providers"] = {
        **{k: v for k, v in (current.get("providers") or {}).items() if k in providers},
        **providers,
    }
    current["enabled_providers"] = list(providers)
    model = str(current.get("model") or "")
    if model.split("/")[0] not in providers:
        first = next(iter(providers))
        current["model"] = f"{first}/{next(iter(providers[first].get('models') or {'default': {}}))}"
    try:
        texts = Prompts.load(opencode_ids(current))
    except PromptError as e:
        raise InitError(str(e)) from None
    mcp = current.setdefault("mcp", {})
    timeouts = mcp.setdefault("timeout", {})
    timeouts["execution"] = max(int(timeouts.get("execution", 0)), EXECUTION_TIMEOUT_MS)
    mcp.setdefault("servers", {})["cutout"] = {
        "type": "local",
        "codemode": False,
        "command": [sys.executable, "-m", "cutout", "hub"],  # in OpenCode's folder: the project
    }
    mine = [{"action": a, "resource": "*", "effect": "ask"} for a in ASKED]
    current["permissions"] = [
        p for p in current.get("permissions") or [] if p.get("action") not in ASKED
    ] + mine
    agents: dict[str, Any] = current["agents"] if isinstance(current.get("agents"), dict) else {}
    agents["cutout"] = {
        "mode": "primary",
        "description": "The driver: plans the task and delegates the work through Cutout",
        "system": texts.text("driver-role.md"),  # replaces OpenCode's own opening
    }
    current["agents"] = agents
    current["default_agent"] = "cutout"
    skills_dir = str(folder / "skills")
    current["skills"] = [s for s in current.get("skills") or [] if s != skills_dir] + [skills_dir]
    (folder / "plugins" / "cutout").mkdir(parents=True, exist_ok=True)
    (folder / "skills" / "cutout").mkdir(parents=True, exist_ok=True)
    shutil.copyfile(PLUGIN, folder / "plugins" / "cutout" / "index.ts")
    (folder / "skills" / "cutout" / "SKILL.md").write_text(texts.text("driver-skill.md") + "\n")
    write_private(target, json.dumps(current, indent=2) + "\n")
    return [
        f"wrote {target} (providers: {', '.join(providers)}; model {current['model']})",
        f"installed the plugin and the skill in {folder}"
        + (f" (the driver's texts: your folder {texts.folder})" if texts.folder else ""),
        "next: `cutout doctor`, then `cutout` in a project",
    ]


def _written_key(value: Any, name: str = "") -> str | None:
    """The name of a credential field holding a value rather than an `{env:...}` or `{file:...}` reference."""
    if isinstance(value, dict):
        return next((f for k, v in value.items() if (f := _written_key(v, str(k))) is not None), None)
    if isinstance(value, list):
        return next((f for v in value if (f := _written_key(v, name)) is not None), None)
    if isinstance(value, str) and value and CREDENTIAL.search(name) and not REFERENCE.search(value):
        return name
    return None


def _local(url: str) -> bool:
    """A provider's address on this machine or the local network."""
    host = urlsplit(url).hostname or ""
    if host in ("localhost",) or host.endswith(".local"):
        return True
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return False
    return address.is_loopback or address.is_private or address.is_link_local
