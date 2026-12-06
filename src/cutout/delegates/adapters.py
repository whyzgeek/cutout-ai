"""Foreign-harness adapters (R4.2): how each harness is started in its container, with its own tools off
(R5.5, R9.4), and what the hub needs to know to drive it.

- `claude-code`: Claude Code through `claude-agent-acp`. Its built-in tools are limited to WebSearch and
  WebFetch through the session's `_meta.claudeCode.options.tools`, and it reads no settings files
  (`settingSources: []`). Its raw SDK messages report the model before the first turn and on every reply (M0
  check 7), so the model is checked per turn. MCP tool calls still raise ACP permission requests: the hub
  answers "allow once" for its own tools and the web tools, never "allow always" (M0 check 1).
- `opencode`: OpenCode (`opencode acp`) on the profile's OpenAI-compatible provider, configured through
  `OPENCODE_CONFIG_CONTENT`: its own tools off by an allowlist (deny everything, then allow only the web
  tools, Code Mode's `execute`, which is the only route to MCP tools, and the hub's tools; M0 found a denylist
  misses built-ins), automations off, only that provider enabled (the ACP `model` option otherwise offers the
  whole public catalogue), the key referenced by its variable's name. OpenCode reports nothing per turn about
  which model answered: the model is selected and checked before the first turn only (a stated limit, R4.7).
- `command`: any ACP agent started from the profile's `command` (the test fake).
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from cutout.config import Profile
from cutout.delegates.container import HOME

WEB_TOOLS = ["WebSearch", "WebFetch"]
_OURS = re.compile(r"^(mcp__cutout__|cutout_)[A-Za-z0-9_]+$")  # the hub's own tools, exactly


@dataclass(frozen=True)
class Harness:
    argv: list[str]
    env: dict[str, str] = field(default_factory=dict)  # set inside the container; never a secret
    session: dict[str, Any] = field(default_factory=dict)  # extra fields of ACP session/new (`_meta`)
    allow: Callable[[str, str | None], bool] = lambda title, kind: False  # permission requests allowed once
    model: str | None = None  # the model to select and check; None: the harness has no model choice
    reports_model: bool = False  # it says which model answered each turn (checked per turn)
    helpers: tuple[str, ...] = ()  # also accepted for the harness's helper work (sub-agents, summaries)
    only_prefix: str | None = None  # every model it offers must start with this (one provider enabled)


def for_profile(p: Profile, transcripts: bool = False) -> Harness:
    """The profile's harness adapter. `transcripts`: the harness also reports what its model is sent (the hub
    keeps the delegate's transcript, `[delegates] keep_transcripts`)."""
    if p.harness == "claude-code":
        return _claude_code(p, transcripts)
    if p.harness == "opencode":
        return _opencode(p)
    if p.harness == "command":
        assert p.command is not None
        return Harness(argv=p.command)
    raise ValueError(f"no adapter for {p.harness} yet")


def _claude_code(p: Profile, transcripts: bool = False) -> Harness:
    def allow(title: str, kind: str | None) -> bool:  # by exact name only: a kind like "search" covers Grep
        return bool(_OURS.match(title)) or title in WEB_TOOLS

    return Harness(
        argv=["claude-agent-acp"],
        env={
            "CLAUDE_CONFIG_DIR": f"{HOME}/.claude",
            "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",
            "DISABLE_AUTOUPDATER": "1",
            "DISABLE_TELEMETRY": "1",
            "DISABLE_ERROR_REPORTING": "1",
        },
        session={
            "claudeCode": {
                "options": {"tools": WEB_TOOLS, "settingSources": []},
                "emitRawSDKMessages": [
                    {"type": "system", "subtype": "init"},
                    {"type": "assistant"},
                    {"type": "result"},
                    *([{"type": "user"}] if transcripts else []),  # the tool results its model is sent
                ],
            }
        },
        allow=allow,
        model=p.model,
        reports_model=True,
        helpers=(p.helper_model,) if p.helper_model else (),
    )


OPENCODE_PROVIDER = "cloud"  # the one provider in the delegate's OpenCode config
OPENCODE_MODEL = f"{OPENCODE_PROVIDER}/delegate"


def opencode_config(p: Profile) -> dict[str, Any]:
    allowed = ["webfetch", "websearch", "execute", "cutout_*"]
    return {
        "$schema": "https://opencode.ai/config.json",
        "model": OPENCODE_MODEL,
        "enabled_providers": [OPENCODE_PROVIDER],
        "providers": {
            OPENCODE_PROVIDER: {
                "name": "the profile's provider",
                "package": "@opencode/ai/providers/openai-compatible",
                "settings": {
                    "baseURL": p.base_url,
                    "apiKey": f"{{env:{p.auth_env}}}",
                },  # the name, not the key
                "models": {"delegate": {"modelID": p.model, "name": p.model}},
            }
        },
        "permissions": [{"action": "*", "resource": "*", "effect": "deny"}]
        + [{"action": a, "resource": "*", "effect": "allow"} for a in allowed],
        "automations": False,
        "autoupdate": False,
        "share": "disabled",
    }


def _opencode(p: Profile) -> Harness:
    def allow(title: str, kind: str | None) -> bool:  # by exact name only
        return bool(_OURS.match(title)) or title in ("webfetch", "websearch")

    return Harness(
        argv=["opencode", "acp"],
        env={"OPENCODE_CONFIG_CONTENT": json.dumps(opencode_config(p)), "OPENCODE_DISABLE_AUTOUPDATE": "1"},
        allow=allow,
        model=OPENCODE_MODEL,
        only_prefix=f"{OPENCODE_PROVIDER}/",  # proves `enabled_providers` held: nothing else is on offer
    )
