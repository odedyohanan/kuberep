from __future__ import annotations

import os
from abc import ABC, abstractmethod
from pathlib import Path
from typing import ClassVar

from .. import tools
from ..config import Capability, TopologySpec
from ..errors import PrerequisiteError, SafetyError
from ..kube import Kube
from ..state import CLUSTER_PREFIX, EnvState
from . import docker


class Backend(ABC):
    """Lifecycle contract for one environment's cluster."""

    NAME: ClassVar[str]
    CAPABILITIES: ClassVar[frozenset[Capability]]
    REQUIRED_TOOLS: ClassVar[tuple[str, ...]] = ("kubectl",)

    def __init__(self, state: EnvState, topology: TopologySpec, kubernetes_version: str | None = None):
        self.state = state
        self.topology = topology
        self.kubernetes_version = kubernetes_version
        if not state.cluster_name.startswith(CLUSTER_PREFIX) and self.NAME != "existing":
            raise SafetyError(f"cluster name '{state.cluster_name}' lacks the '{CLUSTER_PREFIX}' prefix")

    # ------------------------------------------------------------ helpers
    @property
    def kubeconfig(self) -> Path:
        return Path(self.state.kubeconfig)

    def kube(self) -> Kube:
        return Kube(self.kubeconfig)

    @property
    def control_plane_args(self) -> dict[str, dict[str, str]]:
        """The profile's ``control_plane_args`` (component -> {flag: value}), from the saved state."""
        raw = (self.state.effective_profile or {}).get("control_plane_args") or {}
        return {c: dict(f) for c, f in raw.items() if f}

    @classmethod
    def check_prerequisites(cls) -> None:
        for t in cls.REQUIRED_TOOLS:
            tools.require(t)
        if "docker" in cls.REQUIRED_TOOLS and docker.info() is None:
            host = os.environ.get("DOCKER_HOST")
            raise PrerequisiteError(
                "the Docker-compatible container runtime is not reachable"
                + (f" (DOCKER_HOST={host})" if host else ""),
                hint="start Docker Desktop / `colima start` (or fix DOCKER_HOST / the docker context) "
                "and check `docker info`",
            )

    # ------------------------------------------------------------ contract
    @abstractmethod
    def create(self) -> None:
        """Provision the cluster and write the isolated kubeconfig. Must be idempotent-safe."""

    @abstractmethod
    def exists(self) -> bool: ...

    @abstractmethod
    def destroy(self) -> None:
        """Delete everything this backend created. Must tolerate partial creation."""

    def stop(self) -> None:
        raise NotImplementedError(f"backend '{self.NAME}' cannot stop/start")

    def start(self) -> None:
        raise NotImplementedError(f"backend '{self.NAME}' cannot stop/start")

    def apply_topology(self) -> None:  # noqa: B027 - optional hook, default: nothing to do
        """Create virtual nodes / label real nodes according to the topology."""

    def default_kubernetes_version(self) -> str | None:
        """Kubernetes version used when none is requested (None: decided by the cluster)."""
        return None

    def containers(self) -> list[str]:
        """Names of the docker containers backing this environment (empty if not container-based)."""
        return []

    def wait_ready(self, timeout: float = 300) -> float:
        kube = self.kube()
        expected = self.topology.total()
        return kube.wait_for(f"{expected} Ready nodes", lambda: kube.nodes_ready(expected), timeout)

    def diagnostics(self, out: Path) -> list[str]:
        return self.kube().dump_diagnostics(out)

    def describe(self) -> dict:
        return {
            "backend": self.NAME,
            "cluster": self.state.cluster_name,
            "capabilities": sorted(c.value for c in self.CAPABILITIES),
        }
