"""Render a TopologySpec into kind node configs and KWOK fake Node objects.

Labels applied to every node:
  kuberep.dev/pool=<pool>          kuberep.dev/node-kind=real|virtual
  topology.kubernetes.io/zone      (if the pool sets ``zone``)
  kuberep.dev/gpu-model            (if the pool sets ``gpu_model``)
Virtual nodes additionally carry the upstream KWOK conventions: annotation
``kwok.x-k8s.io/node: fake``, label ``type: kwok`` and taint ``kwok.x-k8s.io/node=fake:NoSchedule``
so that system pods (Volcano, Kueue controllers, ...) never land on nodes that cannot run them.
"""

from __future__ import annotations

from typing import Any

from .config import NodePool, TopologySpec
from .safety import OWNED_LABELS

POOL_LABEL = "kuberep.dev/pool"
NODE_KIND_LABEL = "kuberep.dev/node-kind"
GPU_MODEL_LABEL = "kuberep.dev/gpu-model"
ZONE_LABEL = "topology.kubernetes.io/zone"
KWOK_TAINT = {"key": "kwok.x-k8s.io/node", "value": "fake", "effect": "NoSchedule"}
KWOK_TOLERATION = {"key": "kwok.x-k8s.io/node", "operator": "Exists", "effect": "NoSchedule"}


def pool_labels(pool: NodePool) -> dict[str, str]:
    labels = {POOL_LABEL: pool.name, NODE_KIND_LABEL: pool.kind, **pool.labels}
    if pool.zone:
        labels[ZONE_LABEL] = pool.zone
    if pool.gpu_model:
        labels[GPU_MODEL_LABEL] = pool.gpu_model
    return labels


def capacity(pool: NodePool) -> dict[str, str]:
    cap = {"cpu": pool.cpu, "memory": pool.memory, "pods": str(pool.pods), **pool.extended_resources}
    if pool.gpus:
        cap[pool.gpu_resource] = str(pool.gpus)
    return cap


def kwok_node_name(pool: NodePool, i: int) -> str:
    return f"kwok-{pool.name}-{i}"


def kwok_nodes(spec: TopologySpec) -> list[dict[str, Any]]:
    nodes = []
    for pool in spec.virtual_pools:
        for i in range(pool.count):
            name = kwok_node_name(pool, i)
            cap = capacity(pool)
            nodes.append(
                {
                    "apiVersion": "v1",
                    "kind": "Node",
                    "metadata": {
                        "name": name,
                        "annotations": {"kwok.x-k8s.io/node": "fake", "node.alpha.kubernetes.io/ttl": "0"},
                        "labels": {
                            **OWNED_LABELS,
                            **pool_labels(pool),
                            "type": "kwok",
                            "kubernetes.io/hostname": name,
                            "kubernetes.io/os": "linux",
                            "kubernetes.io/arch": "amd64",
                            "kubernetes.io/role": "agent",
                        },
                    },
                    "spec": {
                        "taints": [KWOK_TAINT] + [t.model_dump() for t in pool.taints],
                    },
                    "status": {
                        "allocatable": cap,
                        "capacity": cap,
                        "nodeInfo": {
                            "architecture": "amd64",
                            "operatingSystem": "linux",
                            "kubeletVersion": "fake",
                            "kubeProxyVersion": "fake",
                        },
                    },
                }
            )
    return nodes


def kind_config(spec: TopologySpec, node_image: str | None = None) -> dict[str, Any]:
    """kind Cluster config: one control-plane plus one worker per real-pool node.

    With zero real workers the single control-plane node is schedulable (kind removes the
    control-plane taint), which keeps hybrid environments light.

    Each node gets its ``kuberep.dev/pool`` label at registration time (kind ``labels``), so the
    backend can later select a pool's nodes by label instead of relying on kind's node naming.
    """
    if any(p.name == "system" for p in spec.pools):
        from .errors import ConfigError

        raise ConfigError("pool name 'system' is reserved for the kind control-plane node")
    nodes: list[dict[str, Any]] = [{"role": "control-plane", "labels": {POOL_LABEL: "system"}}]
    for pool in spec.real_pools:
        for _ in range(pool.count):
            nodes.append({"role": "worker", "labels": {POOL_LABEL: pool.name}})
    if node_image:
        for n in nodes:
            n["image"] = node_image
    return {"kind": "Cluster", "apiVersion": "kind.x-k8s.io/v1alpha4", "nodes": nodes}


def real_node_assignments(spec: TopologySpec, cluster: str) -> dict[str, NodePool]:
    """Map kind worker node names (cluster-worker, cluster-worker2, ...) to pools, in order."""
    out: dict[str, NodePool] = {}
    idx = 0
    for pool in spec.real_pools:
        for _ in range(pool.count):
            idx += 1
            name = f"{cluster}-worker" if idx == 1 else f"{cluster}-worker{idx}"
            out[name] = pool
    return out


def summarize(spec: TopologySpec) -> list[dict[str, Any]]:
    return [
        {
            "pool": p.name,
            "kind": p.kind,
            "count": p.count,
            "capacity_per_node": capacity(p),
            "capacity_semantics": "simulated (advertised only)" if p.kind == "virtual"
            else "not enforced: kind nodes report host capacity",
            "labels": pool_labels(p),
            "taints": [t.model_dump() for t in p.taints],
        }
        for p in spec.pools
    ]
