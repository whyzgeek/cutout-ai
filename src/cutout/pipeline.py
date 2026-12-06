"""The per-call check sequence for proxied tools (architecture §3.4), so far steps 1 to 5:

1. resolve what the call touches;
2. hard rules: Cutout's own files and `secret` paths are refused, with the config rule that would allow it;
3. the driver harness's `deny` rules: refused, with a reason;
4. scope: outside it, the user is asked (a request);
5. the driver harness's `ask` rules: the user is asked (a request);
6. a `sensitive` file to read: the user is asked (only the values the detectors know get stand-ins).
"""

from __future__ import annotations

import re
import shlex
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from cutout.classes import Class, SensitivityMap
from cutout.permissions import Permissions, wildcard
from cutout.scope import ResolvedScope

ACTIONS = {"read": "read", "write": "edit"}
SUBSHELL = re.compile(r"`|\$\(|\n")  # run even inside double quotes: always treated as compound
EFFECT_ORDER = {"allow": 0, "ask": 1, "deny": 2}  # proxied tool -> the driver harness's permission action


@dataclass(frozen=True)
class Refusal:
    text: str  # goes back to the delegate
    rule: str  # what refused it, for the crossing log


@dataclass(frozen=True)
class Checked:
    path: Path
    shown: str  # project-relative (absolute outside the project), for messages and the log
    cls: Class = "normal"
    lowered: bool = False  # `normal` because the user lowered it (findings stay, flagged)
    refusal: Refusal | None = None
    ask: str | None = None  # "scope", "driver ask" or "sensitive": the user decides (steps 4 to 6)


class Pipeline:
    def __init__(self, scope: ResolvedScope, smap: SensitivityMap, permissions: Permissions) -> None:
        self.scope = scope
        self.smap = smap
        self.permissions = permissions

    def check(self, tool: Literal["read", "write"], raw: str) -> Checked:
        path = self.scope.path(raw)
        shown = self.scope.show(path)
        if self.scope.cutout_own(path):
            text = f"refused: {shown} is Cutout's own config or state; no rule allows it"
            return Checked(path, shown, refusal=Refusal(text, "hard rule: Cutout's own files"))
        if tool == "write" and not path.is_relative_to(self.scope.root):
            text = (
                f"refused: {raw} is outside the project; writes there can't be undone, so they aren't offered"
            )
            return Checked(path, shown, refusal=Refusal(text, "outside the project"))
        cls, why = self.smap.class_of(shown) if path != self.scope.root else ("normal", "")
        lowered = why.startswith("lowered by")
        if cls == "secret":
            text = f"refused: {shown} is secret ({why}). {_rule_to_add(shown, why)}"
            return Checked(path, shown, cls, refusal=Refusal(text, "hard rule: secret"))
        effect = self.permissions.effect(ACTIONS[tool], shown)
        if effect == "deny":
            text = f"refused: the driver harness's own permissions deny {tool} {shown}"
            return Checked(path, shown, cls, refusal=Refusal(text, "driver deny"))
        allowed = self.scope.can_write(path) if tool == "write" else self.scope.can_read(path)
        if not allowed:
            return Checked(path, shown, cls, lowered, ask="scope")
        if effect == "ask":
            return Checked(path, shown, cls, lowered, ask="driver ask")
        if tool == "read" and cls == "sensitive":
            return Checked(path, shown, cls, lowered, ask="sensitive")
        return Checked(path, shown, cls, lowered)

    def check_command(self, command: str, workdir: str) -> Checked:
        """A proxied command: the driver's `bash`/`shell` rules, then the scope's command patterns. What it
        may touch is enforced by the sandbox, not here."""
        path = self.scope.path(workdir)
        if not path.is_relative_to(self.scope.root) or (
            not self.scope.can_read(path) and path != self.scope.root
        ):
            text = f"refused: the working folder {workdir} is outside this delegation's scope"
            return Checked(path, command, refusal=Refusal(text, "scope"))
        compound, parts = _split_command(command)
        effect = max(
            (self.permissions.strictest(("bash", "shell"), part) for part in parts),
            key=EFFECT_ORDER.__getitem__,
        )
        if effect == "deny":
            text = f"refused: the driver harness's own permissions deny the command {command!r}"
            return Checked(path, command, refusal=Refusal(text, "driver deny"))
        patterns = self.scope.scope.commands
        # a pattern can't vouch for what's chained after it (`pytest x; curl ...`): those go to the user
        in_scope = "*" in patterns or (not compound and any(wildcard(p, command) for p in patterns))
        if not in_scope:
            return Checked(path, command, "sensitive", ask="scope")
        if effect == "ask":
            return Checked(path, command, "sensitive", ask="driver ask")
        return Checked(path, command, "sensitive")


def _rule_to_add(shown: str, why: str) -> str:
    if why.startswith("config rule secret "):
        pattern = why.removeprefix("config rule secret ")
        return f'To allow it, the user can remove "{pattern}" from [rules] secret in their cutout.toml.'
    if why == "raised by the driver model":
        return "Only the user can lower it."
    return (
        "To let delegates see it with stand-ins, the user can add to their own Cutout config (the user "
        "config, not the project's; it applies to every project):\n"
        f'[rules]\nnormal = ["{shown}"]\nsensitive = ["{shown}"]'
    )


def _split_command(command: str) -> tuple[bool, list[str]]:
    """Whether the outer shell would run more than one thing (`;`, `&&`, `|`, redirections, subshells), and
    the command's parts, for the driver's rules. Operators inside quotes don't count; `$(...)`, backticks and
    newlines always do. Unbalanced quotes count as compound."""
    lexer = shlex.shlex(command, posix=True, punctuation_chars=True)
    lexer.whitespace_split = True
    try:
        tokens = list(lexer)
    except ValueError:
        return True, [command]
    operator = re.compile(r"^[();<>|&]+$")
    parts: list[str] = [command]
    current: list[str] = []
    for token in tokens:
        if operator.match(token):
            if current:
                parts.append(" ".join(current))
            current = []
        else:
            current.append(token)
    if current:
        parts.append(" ".join(current))
    compound = SUBSHELL.search(command) is not None or any(operator.match(t) for t in tokens)
    return compound, parts
