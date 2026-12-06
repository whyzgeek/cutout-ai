"""Proxied commands in a `bwrap` sandbox on the host (architecture §5.2; M0 check 5).

A scope check on a command string can't contain what an interpreter does, so the command runs where only
the scope exists: the read scope read-only, the write scope read-write, with `secret` files and Cutout's own
files masked inside them; the system read-only (with only the parts of /etc that tools need), extra
toolchains from `[sandbox] toolchains`, a private empty home, a cleared environment, and no network unless
the scope grants it.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from cutout.config import FILE_NAME, STATE_DIR, SandboxSection
from cutout.scope import ResolvedScope

SYSTEM = ("/usr", "/opt")
SYSTEM_LINKS = {
    "/bin": "usr/bin",
    "/sbin": "usr/sbin",
    "/lib": "usr/lib",
    "/lib64": "usr/lib64",
    "/lib32": "usr/lib32",
}
ETC = (  # what programs read from /etc: libraries, certificates, users, time zones
    "ld.so.cache",
    "ld.so.conf",
    "ld.so.conf.d",
    "ssl",
    "ca-certificates",
    "ca-certificates.conf",
    "pki",
    "localtime",
    "timezone",
    "zoneinfo",
    "nsswitch.conf",
    "alternatives",
    "mime.types",
    "python3",
    "gitconfig",
    "manpath.config",
    "locale.alias",
    "locale.conf",
    "terminfo",
)
ETC_NETWORK = ("resolv.conf", "hosts", "gai.conf", "host.conf")
OUTPUT_LIMIT = 30_000  # characters of output returned


@dataclass(frozen=True)
class Outcome:
    output: str  # stdout and stderr together, cut at OUTPUT_LIMIT
    code: int | None  # None: it timed out
    seconds: float


class SandboxError(RuntimeError):
    pass


Policy = Callable[[Path], str | None]  # a path in the scope -> "mask", "readonly" or None


class Sandbox:
    def __init__(self, section: SandboxSection) -> None:
        self.section = section

    def run(
        self,
        command: str,
        scope: ResolvedScope,
        workdir: Path,
        network: bool,
        timeout: float,
        policy: Policy,
    ) -> Outcome:
        """A proxied command: the scope bound; `policy` decides what inside it is masked or read-only."""
        binds = [(p, "--bind") for p in scope.write] + [(p, "--ro-bind") for p in scope.read]
        guard = scope.root / FILE_NAME
        created = not guard.exists() and any(guard.parent.is_relative_to(p) for p in scope.write)
        try:
            argv = ["/bin/sh", "-c", command]
            return self.run_argv(argv, binds, workdir, network, timeout, policy, scope.root)
        finally:
            if created and guard.exists():  # a command made a Cutout config: it doesn't count
                guard.unlink()

    def run_argv(
        self,
        command: list[str],
        binds: list[tuple[Path, str]],
        workdir: Path,
        network: bool,
        timeout: float,
        policy: Policy,
        root: Path,
    ) -> Outcome:
        bwrap = shutil.which(self.section.bwrap)
        if bwrap is None:
            raise SandboxError(f"no sandbox: {self.section.bwrap} isn't available, so commands can't run")
        home = Path.home()
        argv = [bwrap, "--die-with-parent", "--new-session", "--unshare-all", "--hostname", "sandbox"]
        if network:
            argv.append("--share-net")
        for system in SYSTEM:
            if Path(system).exists():
                argv += ["--ro-bind", system, system]
        for link, target in SYSTEM_LINKS.items():
            if Path(link).is_symlink() or Path(link).exists():
                argv += ["--symlink", target, link]
        for name in ETC + (ETC_NETWORK if network else ()):
            if Path("/etc", name).exists():
                argv += ["--ro-bind", f"/etc/{name}", f"/etc/{name}"]
        argv += ["--proc", "/proc", "--dev", "/dev", "--tmpfs", "/tmp", "--tmpfs", str(home)]
        for tool in self.section.toolchains:
            if tool.exists():
                argv += ["--ro-bind", str(tool), str(tool)]
        for path, how in sorted(binds, key=lambda b: len(b[0].parts)):  # deeper binds win
            if path.exists():
                argv += [how, str(path), str(path)]
        argv += _masks([p for p, _ in binds], policy, root)
        argv += ["--chdir", str(workdir), "--clearenv"]
        path_var = ":".join(
            [*(str(t / "bin") for t in self.section.toolchains), "/usr/local/bin", "/usr/bin", "/bin"]
        )
        argv += ["--setenv", "PATH", path_var, "--setenv", "HOME", str(home), "--setenv", "LANG", "C.UTF-8"]
        argv += ["--setenv", "TMPDIR", "/tmp", *command]
        started = time.monotonic()
        try:
            done = subprocess.run(
                argv, stdin=subprocess.DEVNULL, capture_output=True, timeout=timeout, check=False
            )
        except subprocess.TimeoutExpired as e:
            partial = ((e.stdout or b"") + (e.stderr or b"")).decode(errors="replace")
            return Outcome(_cut(partial), None, round(time.monotonic() - started, 1))
        output = (done.stdout + done.stderr).decode(errors="replace")
        return Outcome(_cut(output), done.returncode, round(time.monotonic() - started, 1))


def _cut(output: str) -> str:
    if len(output) > OUTPUT_LIMIT:
        return output[:OUTPUT_LIMIT] + f"\n[cut at {OUTPUT_LIMIT} characters]"
    return output


def _masks(bases: list[Path], policy: Policy, root: Path) -> list[str]:
    """Cutout's own files masked always; inside the bound paths, what `policy` says: masked (an empty file
    or folder in its place) or read-only. A folder whose files would all be masked goes whole."""
    args: list[str] = []

    def apply(path: Path, action: str | None) -> None:
        nonlocal args
        if action == "mask":
            args += ["--tmpfs", str(path)] if path.is_dir() else ["--ro-bind", "/dev/null", str(path)]
        elif action == "readonly":
            args += ["--ro-bind", str(path), str(path)]

    for own in (root / FILE_NAME, root / STATE_DIR):
        if own.exists() and any(own.is_relative_to(b) for b in bases):
            apply(own, "mask")
    for base in bases:
        if not base.exists():
            continue
        if not base.is_dir():
            apply(base, policy(base))
            continue
        for dirpath, dirnames, filenames in os.walk(base):
            here = Path(dirpath)
            keep = []
            for d in dirnames:
                folder = here / d
                if folder == root / STATE_DIR:
                    continue
                if policy(folder / "_") == "mask":  # a file in it would be masked: the folder goes whole
                    apply(folder, "mask")
                elif not folder.is_symlink():
                    keep.append(d)
            dirnames[:] = keep
            for name in filenames:
                apply(here / name, policy(here / name))
    return args
