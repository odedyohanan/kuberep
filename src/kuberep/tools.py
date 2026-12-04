"""Thin, logged wrappers around external executables (kind, kwokctl, kubectl, helm, docker).

Every command executed is appended to a command journal so users can inspect exactly what
KubeREP did (transparency principle).
"""

from __future__ import annotations

import logging
import os
import shutil
import subprocess
import time
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path

from .errors import CommandError, PrerequisiteError

log = logging.getLogger("kuberep.tools")

INSTALL_HINTS = {
    "docker": "install Docker Desktop, Colima or another Docker-compatible runtime and start it",
    "kind": "https://kind.sigs.k8s.io/docs/user/quick-start/#installation (e.g. `brew install kind`)",
    "kwokctl": "https://kwok.sigs.k8s.io/docs/user/installation/ (e.g. `brew install kwok`)",
    "kubectl": "https://kubernetes.io/docs/tasks/tools/ (e.g. `brew install kubectl`)",
    "helm": "https://helm.sh/docs/intro/install/ (e.g. `brew install helm`)",
}


@dataclass
class CommandJournal:
    """Append-only record of executed commands for the current environment/experiment."""

    path: Path | None = None
    entries: list[dict] = field(default_factory=list)

    def record(self, cmd: Sequence[str], rc: int, seconds: float) -> None:
        entry = {"ts": time.time(), "cmd": [redact(c) for c in cmd], "rc": rc, "seconds": round(seconds, 3)}
        self.entries.append(entry)
        if self.path is not None:
            import json

            self.path.parent.mkdir(parents=True, exist_ok=True)
            with self.path.open("a") as fh:
                fh.write(json.dumps(entry) + "\n")


_journal = CommandJournal()


def redact(text: str) -> str:
    """Remove local identity from artifacts: the home directory becomes '~', KUBEREP_HOME (when it is
    elsewhere) becomes '$KUBEREP_HOME', and any other /Users/<user> or /home/<user> path prefix of the
    current user becomes '~' as well."""
    import getpass
    import os
    import re

    home = str(Path.home())
    kh = os.environ.get("KUBEREP_HOME")
    if kh:
        kh = str(Path(kh).expanduser())
        if home and not kh.startswith(home):
            text = text.replace(kh, "$KUBEREP_HOME")
    if home and home != "/":
        text = text.replace(home, "~")
    try:
        user = getpass.getuser()
    except Exception:  # noqa: BLE001 - no user name available
        user = ""
    if user:
        text = re.sub(rf"/(?:Users|home)/{re.escape(user)}(?=/|\b)", "~", text)
    return text


def isolated_kubeconfig_env() -> str:
    """Value for KUBECONFIG in subprocesses: a path under KUBEREP_HOME that is never created."""
    from .state import home

    return str(home() / "no-default-kubeconfig" / "config")


def isolated_cache_env() -> dict[str, str]:
    """Cache directories for kubectl (KUBECACHEDIR) and helm under KUBEREP_HOME/cache."""
    from .state import home

    cache = home() / "cache"
    return {"KUBECACHEDIR": str(cache / "kube"), "HELM_CACHE_HOME": str(cache / "helm")}


def set_journal(path: Path | None) -> None:
    _journal.path = path


def which(tool: str) -> str | None:
    return shutil.which(tool)


def require(tool: str) -> str:
    path = which(tool)
    if path is None:
        raise PrerequisiteError(f"required tool '{tool}' not found on PATH", hint=INSTALL_HINTS.get(tool))
    return path


def run(
    cmd: Sequence[str],
    *,
    check: bool = True,
    timeout: float | None = 600,
    input: str | None = None,
    env: dict[str, str] | None = None,
    quiet: bool = False,
) -> subprocess.CompletedProcess[str]:
    """Run a command, capture output, journal it, raise CommandError on failure."""
    require(cmd[0])
    full_env = os.environ.copy()
    # Safety (K-ARCH-11): no subprocess may ever fall back to the user's kubeconfig. Every KubeREP
    # call passes --kubeconfig explicitly; anything that forgets it sees an empty config instead.
    full_env["KUBECONFIG"] = isolated_kubeconfig_env()
    # ... and must not write into the user's ~/.kube (kubectl discovery/http cache) or helm cache.
    full_env.update(isolated_cache_env())
    if env:
        full_env.update(env)
    if not quiet:
        log.info("$ %s", " ".join(cmd))
    start = time.monotonic()
    try:
        proc = subprocess.run(
            list(cmd), capture_output=True, text=True, timeout=timeout, input=input, env=full_env
        )
    except subprocess.TimeoutExpired as exc:
        _journal.record(cmd, -1, time.monotonic() - start)
        raise CommandError(list(cmd), -1, f"timed out after {timeout}s") from exc
    _journal.record(cmd, proc.returncode, time.monotonic() - start)
    if check and proc.returncode != 0:
        raise CommandError(list(cmd), proc.returncode, proc.stderr, proc.stdout)
    return proc


def tool_version(tool: str) -> str | None:
    """Best-effort version string of an installed tool (None if missing/unknown)."""
    args = {
        "kind": ["kind", "version"],
        "kwokctl": ["kwokctl", "--version"],
        "kubectl": ["kubectl", "version", "--client", "-o", "yaml"],
        "helm": ["helm", "version", "--short"],
        "docker": ["docker", "version", "--format", "{{.Server.Version}}"],
    }.get(tool, [tool, "--version"])
    if which(tool) is None:
        return None
    try:
        proc = subprocess.run(args, capture_output=True, text=True, timeout=20)
    except (OSError, subprocess.TimeoutExpired):
        return None
    out = (proc.stdout or proc.stderr).strip()
    if tool == "kubectl":
        for line in out.splitlines():
            if "gitVersion" in line:
                return line.split(":", 1)[1].strip()
    return out.splitlines()[0] if out and proc.returncode == 0 else None
