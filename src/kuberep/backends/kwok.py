from __future__ import annotations

import hashlib
import random
import re
import socket
from pathlib import Path

from .. import tools
from ..config import Capability
from ..errors import CommandError, SafetyError
from ..safety import assert_local_cluster, default_kubeconfig_paths
from ..topology import kwok_nodes
from .base import Backend
from .hybrid import kwok_stage_files


def _digest(paths: list[Path]) -> dict[str, str | None]:
    return {str(p): hashlib.sha256(p.read_bytes()).hexdigest() if p.exists() else None for p in paths}


def docker_published_ports() -> set[int]:
    """Host ports published by any running container (kwokctl's own free-port probe misses these when
    the container runtime publishes ports inside a VM, e.g. Docker Desktop)."""
    proc = tools.run(["docker", "ps", "--format", "{{.Ports}}"], check=False, quiet=True)
    return {int(m) for m in re.findall(r":(\d+)->", proc.stdout or "")}


def free_apiserver_port(lo: int = 32000, hi: int = 32700) -> int:
    used = docker_published_ports()
    for port in random.Random().sample(range(lo, hi), hi - lo):
        if port in used:
            continue
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            try:
                s.bind(("127.0.0.1", port))
            except OSError:
                continue
        return port
    raise CommandError(["pick-port"], 1, f"no free host port in {lo}-{hi}")


class KwokBackend(Backend):
    """Standalone kwokctl cluster: real apiserver/scheduler/controller-manager, virtual nodes only.

    By default kwokctl merges a context into $KUBECONFIG / ~/.kube/config and makes it current.
    KubeREP passes ``--kubeconfig ""`` (skip that merge) and sets KWOK_WORKDIR to the environment
    directory, then copies ``<workdir>/clusters/<name>/kubeconfig.yaml``. As a belt-and-braces
    check, every kwokctl call verifies the default kubeconfig files are byte-identical afterwards.
    """

    NAME = "kwok"
    CAPABILITIES = frozenset(
        {
            Capability.VIRTUAL_NODES,
            Capability.POD_LIFECYCLE_SIMULATION,
            Capability.CONTROL_PLANE,
            Capability.STOP_START,
        }
    )
    REQUIRED_TOOLS = ("docker", "kwokctl", "kubectl")

    @property
    def _env(self) -> dict[str, str]:
        return {"KWOK_WORKDIR": str(self.state.dir / "kwok")}

    @property
    def _short(self) -> str:
        return self.state.cluster_name

    def _kwokctl(self, *args: str, timeout: float = 900, check: bool = True):
        before = _digest(default_kubeconfig_paths())
        proc = tools.run(["kwokctl", "--name", self._short, *args], env=self._env, timeout=timeout,
                         check=check)
        if _digest(default_kubeconfig_paths()) != before:
            raise SafetyError("kwokctl modified the default kubeconfig; aborting (please report this)")
        return proc

    def exists(self) -> bool:
        proc = tools.run(["kwokctl", "get", "clusters"], env=self._env, check=False, quiet=True)
        return self._short in proc.stdout.split()

    def create(self) -> None:
        if not self.exists():
            args = ["create", "cluster", "--runtime", "docker", "--wait", "5m", "--kubeconfig", "",
                    "--kube-apiserver-port", str(free_apiserver_port())]
            for f in kwok_stage_files():
                args += ["--config", str(f)]
            if self.kubernetes_version:
                args += ["--kube-version", self.kubernetes_version]
            self._kwokctl(*args)
        src = self.state.dir / "kwok" / "clusters" / self._short / "kubeconfig.yaml"
        if not src.exists():
            raise SafetyError("kwokctl did not produce a cluster kubeconfig in the KubeREP work directory")
        self.kubeconfig.write_text(src.read_text())
        assert_local_cluster(self.kubeconfig)

    def apply_topology(self) -> None:
        self.kube().apply_objects(kwok_nodes(self.topology))

    def stop(self) -> None:
        self._kwokctl("stop", "cluster")

    def start(self) -> None:
        self._kwokctl("start", "cluster")

    def destroy(self) -> None:
        if not self.exists():
            return
        try:
            # kwokctl 0.8 rejects `delete --kubeconfig ""` ("empty path"); give it a scratch file so the
            # default kubeconfig is never touched
            scratch = self.state.dir / "kwokctl-delete-kubeconfig.yaml"
            scratch.parent.mkdir(parents=True, exist_ok=True)
            scratch.write_text("apiVersion: v1\nkind: Config\nclusters: []\ncontexts: []\nusers: []\n")
            self._kwokctl("delete", "cluster", "--kubeconfig", str(scratch))
        except CommandError:
            if self.exists():
                raise
