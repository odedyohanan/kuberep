from __future__ import annotations

from abc import ABC, abstractmethod
from pathlib import Path
from typing import ClassVar

from .. import tools
from ..config import Capability, TopologySpec
from ..errors import PrerequisiteError, SafetyError
from ..kube import Kube
from ..state import CLUSTER_PREFIX, EnvState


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

    @classmethod
    def check_prerequisites(cls) -> None:
        for t in cls.REQUIRED_TOOLS:
            tools.require(t)
        if "docker" in cls.REQUIRED_TOOLS:
            proc = tools.run(["docker", "info", "--format", "{{.ServerVersion}}"], check=False, timeout=30)
            if proc.returncode != 0:
                raise PrerequisiteError(
                    "the Docker-compatible container runtime is not reachable",
                    hint="start Docker Desktop / `colima start` and retry; check `docker info`",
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

    def apply_topology(self) -> None:
        """Create virtual nodes / label real nodes according to the topology."""

    def wait_ready(self, timeout: float = 300) -> float:
        kube = self.kube()
        expected = self.topology.total() + (1 if self.NAME in ("kind", "hybrid") else 0)
        return kube.wait_for(f"{expected} Ready nodes", lambda: kube.nodes_ready(expected), timeout)

    def diagnostics(self, out: Path) -> list[str]:
        return self.kube().dump_diagnostics(out)

    def describe(self) -> dict:
        return {
            "backend": self.NAME,
            "cluster": self.state.cluster_name,
            "capabilities": sorted(c.value for c in self.CAPABILITIES),
        }
