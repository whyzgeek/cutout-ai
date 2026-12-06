"""The return scan: what a delegation changed, checked mechanically for things to flag (R7.4; §4.5).

The hub, not the model, compares the write scope (and approved extra paths) with the checkpoint and looks at
the lines a delegation added for: new URLs and network calls, dependency changes, credential reads, and real
values from the mapping store written into files (for example by a command whose arguments were mapped back).
It flags; it doesn't block. Flags never quote a real value.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from pathlib import PurePosixPath

MAX_FLAGS = 12
MAX_PER_FILE = 3

URL = re.compile(r"\b(?:https?|wss?|ftp)://(?:[^/\s@]+@)?([A-Za-z0-9.-]+)")  # the host, never user:pass
LOCAL_HOSTS = {"localhost", "127.0.0.1", "0.0.0.0", "example.com", "example.org", "example.net"}
NETWORK = re.compile(
    r"\b(requests\.(?:get|post|put|patch|delete|request)|httpx\.\w+|urllib\.request\.\w+|urlopen|aiohttp\.\w+"
    r"|fetch|axios(?:\.\w+)?|http\.(?:get|request)|socket\.(?:socket|create_connection)|curl|wget"
    r"|net\.Dial\w*|smtplib\.SMTP\w*)\s*\(?"
)
CREDENTIAL = re.compile(
    r"(os\.environ(?:\.get)?\s*[\[(]\s*['\"][A-Z0-9_]+['\"]\s*[\])]?|os\.getenv\(\s*['\"][A-Z0-9_]+['\"]\s*\)"
    r"|process\.env\.[A-Z0-9_]+|ENV\[\s*['\"][A-Z0-9_]+['\"]\s*\]|~/\.(?:ssh|aws|netrc|gnupg)\S*|(?<![\w.])\.env\b)"
)
CREDENTIAL_WORDS = re.compile(
    r"KEY|TOKEN|SECRET|PASS|PWD|CRED|AUTH|\.ssh|\.aws|\.netrc|\.gnupg|(?<![\w.])\.env\b"
)
DEPENDENCY_FILES = {
    "requirements.txt",
    "requirements-dev.txt",
    "pyproject.toml",
    "setup.py",
    "setup.cfg",
    "Pipfile",
    "Pipfile.lock",
    "poetry.lock",
    "uv.lock",
    "package.json",
    "package-lock.json",
    "yarn.lock",
    "pnpm-lock.yaml",
    "Cargo.toml",
    "Cargo.lock",
    "go.mod",
    "go.sum",
    "Gemfile",
    "Gemfile.lock",
    "pom.xml",
    "build.gradle",
    "build.gradle.kts",
    "composer.json",
    "composer.lock",
}


def scan(changes: Iterable[tuple[str, str | None, str | None]], known: dict[str, str]) -> list[str]:
    """Flags for (path, text before, text now) changes, the most serious first. `known`: real value -> its
    type, from the mapping store."""
    flags: list[str] = []
    for path, before, now in changes:
        if before is None or now is None:  # binary or very large: a leak could hide there
            flags.append(f"{path}: changed but not scanned (binary or over 1 MB)")
            continue
        old = set(before.splitlines())
        added = [line for line in now.splitlines() if line not in old]
        kinds = sorted({k for v, k in known.items() if len(v) >= 4 and v in now and v not in before})
        file_flags = [f"{path}: a real value ({k}) is written in it" for k in kinds]
        reads = sorted({m.group(0).strip() for line in added for m in CREDENTIAL.finditer(line)})
        file_flags += [f"{path}: reads a credential ({r[:60]})" for r in reads if CREDENTIAL_WORDS.search(r)]
        name = PurePosixPath(path).name
        if name in DEPENDENCY_FILES or name.startswith("requirements"):
            new = [line.strip() for line in added if line.strip() and not line.strip().startswith("#")]
            if new:
                shown = ", ".join("+" + n[:60] for n in new[:3]) + (", ..." if len(new) > 3 else "")
                file_flags.append(f"{path}: dependencies changed ({shown})")
        calls = sorted({m.group(1) for line in added for m in NETWORK.finditer(line)})
        file_flags += [f"{path}: network call ({c})" for c in calls]
        hosts = sorted(
            {h for line in added for h in URL.findall(line)} - set(URL.findall(before)) - LOCAL_HOSTS
        )
        file_flags += [f"{path}: new URL {h}" for h in hosts]
        if len(file_flags) > MAX_PER_FILE + 1:
            file_flags = [*file_flags[:MAX_PER_FILE], f"{path}: {len(file_flags) - MAX_PER_FILE} more"]
        flags += file_flags
    if len(flags) > MAX_FLAGS + 1:
        flags = [*flags[:MAX_FLAGS], f"... and {len(flags) - MAX_FLAGS} more"]
    return flags
