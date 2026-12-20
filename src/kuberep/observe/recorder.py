"""``recorder`` collector: a per-run Parquet dataset of what Kubernetes did with the run's pods.

Files (in the run's result directory, under ``dataset/``):

- ``pod_lifecycle.parquet``        one row per pod and transition, first time seen
- ``node_state.parquet``           node allocatable vs. requested by this run's pods, sampled over time
- ``scheduling_decisions.parquet`` one row per pod (derived from the two above)
- ``dataset.yaml``                 schema, units and the provenance of every column

Every row carries ``run_id``. Provenance follows docs/architecture/metrics.md: ``observed`` is what
the API server reported, ``synthetic`` is a transition KWOK simulated on a virtual node (no
container ran), ``derived`` is computed from the other columns. Times are seconds since the
recorder started (client clock, ms resolution); ``t_api`` columns are the server's own timestamps
(epoch seconds, 1 s resolution).

The sampling interval defaults to 5 s; ``KUBEREP_RECORDER_INTERVAL`` changes it. Writing needs
``pyarrow`` (``pip install 'kuberep[datasets]'``).
"""

from __future__ import annotations

import logging
import os
import threading
from datetime import datetime
from typing import TYPE_CHECKING, Any

from ..errors import ConfigError
from ..safety import RUN_LABEL
from .clock import now
from .collectors import Collector, register_collector
from .metrics import Metric

if TYPE_CHECKING:  # pragma: no cover
    from ..scenarios.base import RunContext
    from .pods import PodRecord

log = logging.getLogger("kuberep.recorder")

DATASET_DIR = "dataset"
SCHEMA_VERSION = 1
VIRTUAL_LABEL = ("type", "kwok")  # KWOK virtual nodes carry type=kwok

LIFECYCLE_COLUMNS = {
    "run_id": "run id",
    "pod_name": "pod name",
    "job": "owning Job name (null for bare pods)",
    "event": "created | scheduled | running | finished | deleted",
    "t": "seconds since the recorder started (client clock)",
    "t_api": "server timestamp of the transition, epoch seconds (null if the API gives none)",
    "node": "node the pod was bound to (null before binding)",
    "virtual_node": "true if that node is a KWOK virtual node",
    "phase": "pod phase when last seen",
    "observed_via": "watch (precise) | list (first seen in a relist: time is an upper bound)",
    "provenance": "observed | synthetic (running/finished on a virtual node)",
}
NODE_COLUMNS = {
    "run_id": "run id",
    "t": "seconds since the recorder started (client clock)",
    "node": "node name",
    "virtual_node": "true for a KWOK virtual node",
    "ready": "node Ready condition",
    "cpu_alloc_m": "allocatable CPU, millicores (observed)",
    "mem_alloc_mi": "allocatable memory, MiB (observed)",
    "gpu_alloc": "allocatable nvidia.com/gpu (observed)",
    "cpu_requested_m": "CPU requested by this run's active pods on the node, millicores (derived)",
    "mem_requested_mi": "memory requested by this run's active pods on the node, MiB (derived)",
    "pod_count": "this run's active pods on the node (derived)",
}
DECISION_COLUMNS = {
    "run_id": "run id",
    "pod_name": "pod name",
    "job": "owning Job name",
    "node": "node chosen by the scheduler (null if never bound)",
    "virtual_node": "true if that node is a KWOK virtual node",
    "cpu_request_m": "CPU request, millicores",
    "mem_request_mi": "memory request, MiB",
    "gpu_request": "nvidia.com/gpu request",
    "t_created": "seconds since recorder start",
    "t_scheduled": "seconds since recorder start (null if never bound)",
    "pending_s": "t_scheduled - t_created (null if never bound or first seen in a relist)",
    "t_running": "seconds since recorder start (synthetic on virtual nodes)",
    "t_finished": "seconds since recorder start (synthetic on virtual nodes)",
    "unschedulable_reason": "last PodScheduled=False message, if any",
    "preempted": "pod carried a DisruptionTarget condition",
    "observed_via": "watch | list",
}


def _cpu_m(q: str | None) -> int:
    from kubernetes.utils.quantity import parse_quantity

    return int(round(float(parse_quantity(q)) * 1000)) if q else 0


def _mem_mi(q: str | None) -> int:
    from kubernetes.utils.quantity import parse_quantity

    return int(round(float(parse_quantity(q)) / 2**20)) if q else 0


def _count(q: str | None) -> int:
    from kubernetes.utils.quantity import parse_quantity

    return int(parse_quantity(q)) if q else 0


def _epoch(ts: Any) -> float | None:
    if ts is None:
        return None
    if isinstance(ts, datetime):
        return ts.timestamp()
    try:
        return datetime.fromisoformat(str(ts).replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def _rel(t: float | None, start: float) -> float | None:
    return None if t is None else round(t - start, 4)


def lifecycle_rows(records: list[PodRecord], start: float, run_id: str, virtual: set[str]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for r in sorted(records, key=lambda r: (r.seen_created or 0, r.name)):
        is_virtual = bool(r.node) and r.node in virtual
        events = [
            ("created", r.seen_created, _epoch(r.server_created)),
            ("scheduled", r.seen_bound, _epoch(r.server_scheduled)),
            ("running", r.seen_running, None),
            ("finished", r.seen_finished, None),
            ("deleted", r.seen_deleted, None),
        ]
        for event, seen, t_api in events:
            if seen is None:
                continue
            simulated = is_virtual and event in ("running", "finished")
            rows.append({
                "run_id": run_id, "pod_name": r.name, "job": r.job, "event": event, "t": _rel(seen, start),
                "t_api": t_api, "node": r.node if event != "created" else None,
                "virtual_node": is_virtual if event != "created" else None, "phase": r.phase,
                "observed_via": (r.bound_via or r.observed_via) if event == "scheduled" else r.observed_via,
                "provenance": "synthetic" if simulated else "observed",
            })
    return rows


def decision_rows(records: list[PodRecord], start: float, run_id: str, virtual: set[str]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for r in sorted(records, key=lambda r: (r.seen_created or 0, r.name)):
        precise = r.observed_via == "watch" and (r.bound_via or "watch") == "watch"
        pending = (r.seen_bound - r.seen_created) if (precise and r.seen_bound and r.seen_created) else None
        rows.append({
            "run_id": run_id, "pod_name": r.name, "job": r.job, "node": r.node,
            "virtual_node": (r.node in virtual) if r.node else None,
            "cpu_request_m": _cpu_m(r.requests.get("cpu")), "mem_request_mi": _mem_mi(r.requests.get("memory")),
            "gpu_request": _count(r.requests.get("nvidia.com/gpu")),
            "t_created": _rel(r.seen_created, start), "t_scheduled": _rel(r.seen_bound, start),
            "pending_s": None if pending is None else round(pending, 4),
            "t_running": _rel(r.seen_running, start), "t_finished": _rel(r.seen_finished, start),
            "unschedulable_reason": r.unschedulable_reason, "preempted": r.preempted,
            "observed_via": r.observed_via,
        })
    return rows


def node_rows(nodes: list[Any], records: list[PodRecord], t: float, run_id: str) -> list[dict[str, Any]]:
    per_node: dict[str, list[int]] = {}
    for r in records:
        if r.active and r.node:
            acc = per_node.setdefault(r.node, [0, 0, 0])
            acc[0] += _cpu_m(r.requests.get("cpu"))
            acc[1] += _mem_mi(r.requests.get("memory"))
            acc[2] += 1
    rows = []
    for n in nodes:
        name = n.metadata.name
        alloc = (n.status.allocatable if n.status else None) or {}
        labels = n.metadata.labels or {}
        cpu, mem, count = per_node.get(name, [0, 0, 0])
        rows.append({
            "run_id": run_id, "t": round(t, 3), "node": name,
            "virtual_node": labels.get(VIRTUAL_LABEL[0]) == VIRTUAL_LABEL[1],
            "ready": any(c.type == "Ready" and c.status == "True" for c in (n.status.conditions or [])),
            "cpu_alloc_m": _cpu_m(alloc.get("cpu")), "mem_alloc_mi": _mem_mi(alloc.get("memory")),
            "gpu_alloc": _count(alloc.get("nvidia.com/gpu")),
            "cpu_requested_m": cpu, "mem_requested_mi": mem, "pod_count": count,
        })
    return rows


def _require_pyarrow() -> Any:
    try:
        import pyarrow  # noqa: F401
        import pyarrow.parquet as pq
    except ImportError as exc:
        raise ConfigError("the recorder collector needs pyarrow",
                          hint="pip install 'kuberep[datasets]'") from exc
    return pq


def write_table(path: Any, rows: list[dict[str, Any]], columns: dict[str, str]) -> None:
    import pyarrow as pa

    pq = _require_pyarrow()
    data = {c: [r.get(c) for r in rows] for c in columns}
    pq.write_table(pa.table(data), path)


@register_collector
class RecorderCollector(Collector):
    NAME = "recorder"
    DESCRIPTION = "Parquet dataset: pod lifecycle, node state over time, per-pod scheduling decisions (dataset/)"

    def __init__(self) -> None:
        self.observer: Any = None
        self.samples: list[dict[str, Any]] = []
        self.errors = 0
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self.interval = float(os.environ.get("KUBEREP_RECORDER_INTERVAL", "5"))

    def start(self, ctx: RunContext) -> None:
        from .pods import PodObserver

        _require_pyarrow()  # fail before the run, not after it
        if self.interval <= 0:
            raise ConfigError("KUBEREP_RECORDER_INTERVAL must be > 0")
        super().start(ctx)
        self.t0 = now()
        self.observer = PodObserver(ctx.kube, ctx.namespace, f"{RUN_LABEL}={ctx.run_id}").start()
        self._thread = threading.Thread(target=self._loop, args=(ctx,), name="recorder-nodes", daemon=True)
        self._thread.start()

    def _sample(self, ctx: RunContext) -> None:
        try:
            nodes = ctx.kube.nodes()
        except Exception:  # noqa: BLE001 - a missed sample is counted, not fatal
            self.errors += 1
            return
        self.samples += node_rows(nodes, self.observer.snapshot(), now() - self.t0, ctx.run_id)

    def _loop(self, ctx: RunContext) -> None:
        while True:
            self._sample(ctx)
            if self._stop.wait(self.interval):
                return

    def stop(self, ctx: RunContext, run_objects: set[str] | None = None) -> list[Metric]:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=30)
        if self.observer is None:
            return []
        self._sample(ctx)  # final state
        self.observer.stop()
        records = self.observer.snapshot()
        virtual = {s["node"] for s in self.samples if s["virtual_node"]}
        lifecycle = lifecycle_rows(records, self.t0, ctx.run_id, virtual)
        decisions = decision_rows(records, self.t0, ctx.run_id, virtual)
        out = ctx.artifacts.dir / DATASET_DIR
        out.mkdir(parents=True, exist_ok=True)
        tables = {
            "pod_lifecycle.parquet": (lifecycle, LIFECYCLE_COLUMNS),
            "node_state.parquet": (self.samples, NODE_COLUMNS),
            "scheduling_decisions.parquet": (decisions, DECISION_COLUMNS),
        }
        for name, (rows, cols) in tables.items():
            write_table(ctx.artifacts.path(f"{DATASET_DIR}/{name}"), rows, cols)
        ctx.artifacts.yaml(f"{DATASET_DIR}/dataset.yaml", {
            "schema_version": SCHEMA_VERSION, "run_id": ctx.run_id, "sample_interval_s": self.interval,
            "node_sample_errors": self.errors,
            "time_origin": "t = client clock seconds since the recorder started; t_api = server epoch seconds",
            "provenance": {
                "observed": "reported by the Kubernetes API server",
                "synthetic": "simulated by KWOK on a virtual node; no container ran",
                "derived": "computed from the other columns",
            },
            "tables": {name: {"rows": len(rows), "columns": cols} for name, (rows, cols) in tables.items()},
        })
        return [
            Metric(name="dataset_pods", value=len(decisions), unit="pods", provenance="measured",
                   source="recorder: pod watch (dataset/scheduling_decisions.parquet)"),
            Metric(name="dataset_node_samples", value=len(self.samples), unit="rows", provenance="measured",
                   source="recorder: node list every sample interval (dataset/node_state.parquet)"),
        ]
