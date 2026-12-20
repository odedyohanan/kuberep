"""Metrics collector abstraction.

Collectors wrap a scenario run: ``start(ctx)`` before the runner, ``stop(ctx)`` after it, returning
metrics and writing raw files into the artifact directory. Lightweight collectors (Kubernetes events,
node inventory) are built in; advanced ones (e.g. Prometheus) can be registered by plugins with
``register_collector``. Scenario-intrinsic observations (the batch runner's pod watch, the network
runner's traffic results) are not collectors: they are part of the scenario's definition.

A profile/experiment lists collectors by name; unknown names are rejected at validation time.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, ClassVar

from .clock import now
from .metrics import Metric

if TYPE_CHECKING:  # pragma: no cover
    from ..scenarios.base import RunContext


class Collector:
    NAME: ClassVar[str]
    DESCRIPTION: ClassVar[str] = ""

    def start(self, ctx: RunContext) -> None:
        self.started = now()

    def stop(self, ctx: RunContext, run_objects: set[str] | None = None) -> list[Metric]:
        return []


COLLECTORS: dict[str, type[Collector]] = {}


def register_collector(cls: type[Collector]) -> type[Collector]:
    COLLECTORS[cls.NAME] = cls
    return cls


def validate_collectors(names: list[str]) -> list[str]:
    return [n for n in names if n not in COLLECTORS]


@register_collector
class KubernetesEventsCollector(Collector):
    NAME = "kubernetes-events"
    DESCRIPTION = "events.k8s.io/v1 events about this run's objects in the workload namespace (events.jsonl)"

    def stop(self, ctx: RunContext, run_objects: set[str] | None = None) -> list[Metric]:
        from .events import collect_events

        events = collect_events(ctx.kube, ctx.namespace)
        # Only events regarding this run's objects (namespace may hold events of earlier runs).
        if run_objects is not None:
            events = [e for e in events if "error" in e or (e.get("regarding") or {}).get("name") in run_objects]
        ctx.artifacts.jsonl("events.jsonl", events)
        return [Metric(name="kubernetes_events", value=len(events), unit="events", provenance="measured",
                       source="events.k8s.io/v1 (filtered to this run's objects)")]


@register_collector
class SchedulingMetricsCollector(Collector):
    NAME = "scheduling-metrics"
    DESCRIPTION = "scheduling metrics from the batch runner's pod watch (always computed by batch scenarios)"


@register_collector
class NodeInventoryCollector(Collector):
    NAME = "node-inventory"
    DESCRIPTION = "nodes, pools, advertised capacity at the end of the run (nodes.json)"

    def stop(self, ctx: RunContext, run_objects: set[str] | None = None) -> list[Metric]:
        nodes = node_inventory(ctx)
        if not ctx.artifacts.path("nodes.json").exists():  # a runner may have written a richer inventory
            ctx.artifacts.json("nodes.json", nodes)
        return [Metric(name="nodes_total", value=len(nodes), unit="nodes", provenance="measured",
                       source="core/v1 nodes")]


def node_inventory(ctx: RunContext) -> list[dict[str, Any]]:
    from ..topology import GPU_MODEL_LABEL, POOL_LABEL

    out = []
    for n in ctx.kube.nodes():
        labels = n.metadata.labels or {}
        alloc = n.status.allocatable or {}
        pool = next((p for p in ctx.topology.pools if p.name == labels.get(POOL_LABEL)), None)
        gres = pool.gpu_resource if pool else "nvidia.com/gpu"
        out.append({
            "name": n.metadata.name,
            "pool": labels.get(POOL_LABEL, "unknown"),
            "kind": labels.get("kuberep.dev/node-kind", "unknown"),
            "gpu_model": labels.get(GPU_MODEL_LABEL),
            "gpu_resource": gres,
            "gpus": int(float(alloc.get(gres, "0") or 0)),
            "allocatable": dict(alloc),
            "kubelet": n.status.node_info.kubelet_version if n.status.node_info else None,
        })
    return out


# Collectors in their own modules register on import.
from . import recorder as _recorder  # noqa: E402,F401
