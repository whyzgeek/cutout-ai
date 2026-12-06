"""The driver harness's own permission rules: the ceiling for every delegate (R3.1, R3.5; steps 3 and 5).

OpenCode 2.4 semantics (opencode.ai/docs/permissions): an ordered list of {action, resource, effect}, the last
matching rule wins; `*` matches anything. Its built-in defaults come first, then the config's (the older
`permission` object, then the `permissions` list), then the default agent's. A proxied `read` is OpenCode's
`read`; a proxied `write` is `edit`. The resource is the project-relative path.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Literal

from cutout.config import DriverSection
from cutout.driver_check import CONFIG_NAMES, read_jsonc

Effect = Literal["allow", "ask", "deny"]
EFFECTS = ("allow", "ask", "deny")
DEFAULTS: list[tuple[str, str, Effect]] = [
    ("*", "*", "allow"),
    ("read", "*.env", "ask"),
    ("read", "*.env.*", "ask"),
    ("read", "*.env.example", "allow"),
]


@dataclass(frozen=True)
class Rule:
    action: str
    resource: str
    effect: Effect

    def matches(self, action: str, resource: str) -> bool:
        return _wild(self.action, action) and _wild(self.resource, resource)


class Permissions:
    def __init__(self, rules: list[Rule]) -> None:
        self.rules = rules

    @classmethod
    def of(cls, driver: DriverSection) -> Permissions:
        rules = [Rule(*r) for r in DEFAULTS]
        for name in CONFIG_NAMES:
            path = driver.config_dir / name
            if path.is_file():
                rules += _from_config(read_jsonc(path))
        return cls(rules)

    def strictest(self, actions: tuple[str, ...], resource: str) -> Effect:
        """The strictest effect among several action names for the same thing (`bash` and `shell`)."""
        order = {"allow": 0, "ask": 1, "deny": 2}
        return max((self.effect(a, resource) for a in actions), key=lambda e: order[e])

    def effect(self, action: str, resource: str) -> Effect:
        found: Effect = "allow"
        for rule in self.rules:
            if rule.matches(action, resource):
                found = rule.effect
        return found


def _from_config(config: dict[str, Any]) -> list[Rule]:
    rules: list[Rule] = []
    legacy = config.get("permission")
    if isinstance(legacy, str) and legacy in EFFECTS:
        rules.append(Rule("*", "*", legacy))  # type: ignore[arg-type]
    elif isinstance(legacy, dict):
        for action, value in legacy.items():
            if isinstance(value, str) and value in EFFECTS:
                rules.append(Rule(action, "*", value))  # type: ignore[arg-type]
            elif isinstance(value, dict):
                rules += [Rule(action, res, eff) for res, eff in value.items() if eff in EFFECTS]
    rules += _ruleset(config.get("permissions"))
    agents = config.get("agents")
    agent = agents.get(config.get("default_agent") or "build") if isinstance(agents, dict) else None
    if isinstance(agent, dict):
        rules += _ruleset(agent.get("permissions"))
    return rules


def _ruleset(value: Any) -> list[Rule]:
    if not isinstance(value, list):
        return []
    return [
        Rule(r["action"], r["resource"], r["effect"])
        for r in value
        if isinstance(r, dict)
        and isinstance(r.get("action"), str)
        and isinstance(r.get("resource"), str)
        and r.get("effect") in EFFECTS
    ]


def wildcard(pattern: str, value: str) -> bool:
    """OpenCode's wildcard match: `*` matches anything (`/` and spaces included), `?` one character."""
    return _wild(pattern, value)


def _wild(pattern: str, value: str) -> bool:
    regex = "".join(".*" if c == "*" else "." if c == "?" else re.escape(c) for c in pattern)
    return re.fullmatch(regex, value, flags=re.DOTALL) is not None
