from __future__ import annotations

import json
from functools import partial
from pathlib import Path

from ..config import Capability
from ..topology import NODE_KIND_LABEL, kwok_nodes
from .kind import KindBackend

VENDOR = Path(__file__).resolve().parent.parent / "catalog" / "vendor" / "kwok-v0.8.0"
KUBEREP_KWOK = Path(__file__).resolve().parent.parent / "catalog" / "kwok"
KWOK_NAMESPACE = "kube-system"
SYSTEM_DAEMONSETS = ("kindnet", "kube-proxy")
LARGE_FLEET_NODES = 250
LARGE_POD_SUBNET = "10.240.0.0/12"


def kwok_stage_files() -> list[Path]:
    """Node stages from upstream stage-fast + the upstream 'general' pod stages.

    The general pod stages honour per-pod annotations, notably
    ``pod-complete.stage.kwok.x-k8s.io/delay`` which Kuberep uses for simulated job durations.
    """
    return ([VENDOR / "stage-node.yaml"] + sorted(VENDOR.glob("pod-general-*.yaml"))
            + [KUBEREP_KWOK / "pod-complete-bare.yaml"])


def kwok_usage_files() -> list[Path]:
    """KubeREP's synthetic usage model (ClusterResourceUsage) and its usage gauges (Metric)."""
    return [KUBEREP_KWOK / "usage.yaml", KUBEREP_KWOK / "metrics.yaml"]


# kwok-controller's HTTP port on every real node (catalog/kwok/metrics-nodeport.yaml).
KWOK_METRICS_NODEPORT = 32247
KWOK_METRICS_SERVICE = KUBEREP_KWOK / "metrics-nodeport.yaml"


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
        for crd in ("clusterresourceusages.kwok.x-k8s.io", "metrics.kwok.x-k8s.io"):
            kube.wait_for(f"{crd} CRD", partial(kube.crd_exists, crd), timeout=120, interval=1)
        for f in kwok_usage_files():
            kube.apply_file(str(f))
        kube.apply_file(str(KWOK_METRICS_SERVICE))
        kube.wait_for(
            "kwok-controller deployment",
            lambda: kube.deployment_ready(KWOK_NAMESPACE, "kwok-controller"),
            timeout=300,
        )

    def cluster_config(self) -> dict:
        cfg = super().cluster_config()
        # kind's default pod subnet 10.244.0.0/16 with /24 per node allows only 256 nodes; the
        # node-ipam controller also allocates a podCIDR to every KWOK node. Larger virtual fleets
        # get a /12 (4096 node CIDRs). 10.240.0.0/12 does not overlap kind's service CIDR.
        if self.topology.total() + 1 > LARGE_FLEET_NODES:
            cfg["networking"] = {"podSubnet": LARGE_POD_SUBNET}
        return cfg

    def keep_system_daemonsets_off_virtual_nodes(self) -> None:
        """kindnet and kube-proxy tolerate every taint, so each KWOK node would get two fake system
        pods (eating 'pods' allocatable and doubling the pod count). Pin them to non-virtual nodes."""
        kube = self.kube()
        affinity = {"nodeAffinity": {"requiredDuringSchedulingIgnoredDuringExecution": {"nodeSelectorTerms": [
            {"matchExpressions": [{"key": NODE_KIND_LABEL, "operator": "NotIn", "values": ["virtual"]}]}]}}}
        patch = json.dumps({"spec": {"template": {"spec": {"affinity": affinity}}}})
        for ds in SYSTEM_DAEMONSETS:
            proc = kube.kubectl("get", "daemonset", "-n", "kube-system", ds, "--ignore-not-found", "-o", "name")
            if proc.stdout.strip():
                kube.kubectl("patch", "daemonset", "-n", "kube-system", ds, "--type", "merge", "-p", patch)
                kube.kubectl("rollout", "status", "daemonset", "-n", "kube-system", ds, "--timeout=180s",
                             timeout=240)

    def apply_topology(self) -> None:
        super().apply_topology()
        if self.topology.virtual_pools:
            self.keep_system_daemonsets_off_virtual_nodes()
            self.install_kwok()
            self.kube().apply_objects(kwok_nodes(self.topology))
