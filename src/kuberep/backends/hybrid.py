from __future__ import annotations

from pathlib import Path

from ..config import Capability
from ..topology import kwok_nodes
from .kind import KindBackend

VENDOR = Path(__file__).resolve().parent.parent / "catalog" / "vendor" / "kwok-v0.8.0"
KWOK_NAMESPACE = "kube-system"


def kwok_stage_files() -> list[Path]:
    """Node stages from upstream stage-fast + the upstream 'general' pod stages.

    The general pod stages honour per-pod annotations, notably
    ``pod-complete.stage.kwok.x-k8s.io/delay`` which Kuberep uses for simulated job durations.
    """
    return [VENDOR / "stage-node.yaml"] + sorted(VENDOR.glob("pod-general-*.yaml"))


class HybridBackend(KindBackend):
    """kind control plane (real system pods) + KWOK controller managing virtual nodes in-cluster.

    Why: Volcano/Kueue controllers and webhooks are real pods and need a real node, while
    experiment workloads target large virtual node fleets. Standalone kwokctl clusters cannot run
    those controllers.
    """

    NAME = "hybrid"
    CAPABILITIES = KindBackend.CAPABILITIES | frozenset(
        {Capability.VIRTUAL_NODES, Capability.POD_LIFECYCLE_SIMULATION}
    )

    def install_kwok(self) -> None:
        kube = self.kube()
        kube.apply_file(str(VENDOR / "kwok.yaml"), server_side=True)
        kube.wait_for(
            "Stage CRD", lambda: kube.crd_exists("stages.kwok.x-k8s.io"), timeout=120, interval=1
        )
        for f in kwok_stage_files():
            kube.apply_file(str(f))
        kube.wait_for(
            "kwok-controller deployment",
            lambda: kube.deployment_ready(KWOK_NAMESPACE, "kwok-controller"),
            timeout=300,
        )

    def apply_topology(self) -> None:
        super().apply_topology()
        if self.topology.virtual_pools:
            self.install_kwok()
            self.kube().apply_objects(kwok_nodes(self.topology))
