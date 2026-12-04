"""Small Docker helpers shared by the container-based backends (kind, kwok, hybrid).

Everything here is read-only except :func:`remove_containers`, which is only ever called with
containers selected by a label that identifies one KubeREP-owned cluster.
"""

from __future__ import annotations

import json
import re
import socket
from dataclasses import dataclass

from .. import tools

_UNITS = {
    "b": 1,
    "kb": 1000,
    "kib": 1024,
    "mb": 1000**2,
    "mib": 1024**2,
    "gb": 1000**3,
    "gib": 1024**3,
    "tb": 1000**4,
    "tib": 1024**4,
}


def parse_size(text: str) -> float:
    """Parse sizes as printed by ``docker stats`` ("312.4MiB", "1.2GiB", "0B") into bytes."""
    m = re.match(r"^\s*([0-9.]+)\s*([A-Za-z]*)\s*$", text)
    if not m:
        raise ValueError(f"cannot parse size '{text}'")
    unit = (m.group(2) or "b").lower()
    if unit not in _UNITS:
        raise ValueError(f"unknown size unit in '{text}'")
    return float(m.group(1)) * _UNITS[unit]


def containers(label: str, *, all_: bool = True) -> list[str]:
    """Names of containers carrying ``label`` (``key=value``)."""
    args = ["docker", "ps", "--filter", f"label={label}", "--format", "{{.Names}}"]
    if all_:
        args.insert(2, "-a")
    proc = tools.run(args, quiet=True, check=False, timeout=60)
    if proc.returncode != 0:
        return []
    return [n for n in proc.stdout.split() if n]


def remove_containers(names: list[str]) -> None:
    if names:
        tools.run(["docker", "rm", "-f", *names], check=False, timeout=300)


@dataclass
class ContainerStats:
    name: str
    memory_bytes: float
    cpu_percent: float


def stats(names: list[str] | None = None) -> list[ContainerStats]:
    """One ``docker stats --no-stream`` sample (running containers only)."""
    args = ["docker", "stats", "--no-stream", "--format", "{{json .}}"]
    if names:
        args += names
    proc = tools.run(args, quiet=True, check=False, timeout=120)
    out: list[ContainerStats] = []
    for line in proc.stdout.splitlines():
        line = line.strip()
        if not line.startswith("{"):
            continue
        row = json.loads(line)
        try:
            mem = parse_size(row.get("MemUsage", "0B").split("/")[0])
            cpu = float(row.get("CPUPerc", "0%").rstrip("%") or 0)
        except ValueError:
            continue
        out.append(ContainerStats(row.get("Name", ""), mem, cpu))
    return out


def published_ports() -> set[int]:
    """Host ports published by any running or stopped container (any owner)."""
    proc = tools.run(["docker", "ps", "-a", "--format", "{{.ID}}"], quiet=True, check=False, timeout=60)
    ids = proc.stdout.split()
    if not ids:
        return set()
    proc = tools.run(["docker", "inspect", "--format", "{{json .HostConfig.PortBindings}}", *ids],
                     quiet=True, check=False, timeout=120)
    ports: set[int] = set()
    for line in proc.stdout.splitlines():
        try:
            bindings = json.loads(line) or {}
        except ValueError:
            continue
        for binds in bindings.values():
            for b in binds or []:
                if str(b.get("HostPort", "")).isdigit():
                    ports.add(int(b["HostPort"]))
    return ports


def free_host_port(avoid: set[int] | None = None) -> int:
    """A TCP port that is free on the loopback interface and not published by any container.

    Published-but-stopped containers keep their binding, so the docker view is consulted as well:
    a port that looks free on the host may still be claimed by another (stopped) cluster.
    """
    taken = published_ports() | set(avoid or ())
    for _ in range(50):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        if port not in taken and 1024 < port < 65535:
            return port
    raise RuntimeError("could not find a free host port")


def info() -> dict | None:
    """``docker info`` as a dict, or None if the daemon is unreachable."""
    if tools.which("docker") is None:
        return None
    proc = tools.run(["docker", "info", "--format", "{{json .}}"], quiet=True, check=False, timeout=30)
    if proc.returncode != 0:
        return None
    try:
        data = json.loads(proc.stdout)
    except ValueError:
        return None
    # `docker info` exits 0 with ServerErrors when the CLI works but the daemon does not.
    if data.get("ServerErrors") or not data.get("ServerVersion"):
        return None
    return data
