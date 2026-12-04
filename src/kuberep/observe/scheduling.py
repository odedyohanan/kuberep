"""Scheduling metrics computed from observed pod records.

Definitions (identical across stacks so comparisons are meaningful):
  submit            local time KubeREP created the job object (measured)
  admitted          stack admission time (Kueue: Workload QuotaReserved/Admitted; others: n/a)
  job_start         time the LAST pod of the job was observed bound (all replicas placed)
  queue_wait        job_start - submit (includes admission + scheduling + gang waiting)
  pod_sched_latency pod observed bound - pod observed created (pod scheduling time only)
  job_completion    last pod observed Succeeded - submit; *simulated* on KWOK nodes
GPU allocation/fragmentation are DERIVED from requests vs advertised capacity, never utilization.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from typing import Any

from ..scheduling.base import JobTimes
from ..workloads.model import BatchWorkload
from .metrics import Metric, distribution, unavailable
from .pods import PodRecord


def _qty(v: str | None) -> float:
    if not v:
        return 0.0
    from kubernetes.utils.quantity import parse_quantity

    return float(parse_quantity(v))


def per_job(
    workload: BatchWorkload,
    submits: dict[str, float],
    pods: list[PodRecord],
    job_times: dict[str, JobTimes],
) -> list[dict[str, Any]]:
    by_job: dict[str, list[PodRecord]] = defaultdict(list)
    for p in pods:
        if p.job:
            by_job[p.job].append(p)
    rows = []
    for j in workload.jobs:
        ps = by_job.get(j.id, [])
        sub = submits.get(j.id)
        bound = [p.seen_bound for p in ps if p.seen_bound]
        finished = [p.seen_finished for p in ps if p.seen_finished and p.phase == "Succeeded"]
        all_bound = len(bound) >= j.replicas and len(ps) >= j.replicas
        start = max(bound) if all_bound else None
        done = max(finished) if len(finished) >= j.replicas else None
        jt = job_times.get(j.id, JobTimes())
        rows.append(
            {
                "job": j.id,
                "class": j.workload_class,
                "replicas": j.replicas,
                "gpus_per_pod": j.gpus,
                "arrival_s": j.arrival_s,
                "submitted": sub,
                "admitted": jt.admitted,
                "admission_source": jt.admission_source,
                "pods_observed": len(ps),
                "pods_bound": len(bound),
                "job_start": start,
                "job_done": done,
                "queue_wait_s": round(start - sub, 4) if start and sub else None,
                "admission_wait_s": round(jt.admitted - sub, 4) if jt.admitted and sub else None,
                "completion_s": round(done - sub, 4) if done and sub else None,
                "nodes": sorted({p.node for p in ps if p.node}),
                "status": "completed" if done else ("running" if all_bound else ("partial" if bound else "pending")),
            }
        )
    return rows


def compute(
    workload: BatchWorkload,
    submits: dict[str, float],
    pods: list[PodRecord],
    job_times: dict[str, JobTimes],
    nodes: list[dict[str, Any]],
    target: str,
    stack_has_admission: bool,
    samples: list[tuple[float, list[PodRecord]]] | None = None,
) -> tuple[list[Metric], list[dict[str, Any]]]:
    rows = per_job(workload, submits, pods, job_times)
    metrics: list[Metric] = []
    simulated = target == "virtual"
    metrics.append(Metric(name="jobs_submitted", value=len(submits), provenance="measured", source="kuberep"))
    metrics.append(
        Metric(name="jobs_started", value=sum(1 for r in rows if r["job_start"]), provenance="measured",
               source="pod watch", description="jobs whose replicas were all bound to nodes")
    )
    metrics.append(
        Metric(name="jobs_completed", value=sum(1 for r in rows if r["job_done"]),
               provenance="simulated" if simulated else "measured",
               source="KWOK pod-complete stage" if simulated else "pod watch")
    )
    metrics.append(
        Metric(name="jobs_pending_at_end", value=sum(1 for r in rows if r["status"] in ("pending", "partial")),
               provenance="measured", source="pod watch")
    )
    metrics.append(
        Metric(name="partial_placements_at_end", value=sum(1 for r in rows if r["status"] == "partial"),
               provenance="measured", source="pod watch",
               description="jobs with some but not all pods bound (gang-scheduling indicator)")
    )
    qw = [r["queue_wait_s"] for r in rows if r["queue_wait_s"] is not None]
    metrics.append(Metric(name="queue_wait_s", value=distribution(qw), unit="s", provenance="measured",
                          source="client watch (submit -> last pod bound)", samples=len(qw)))
    lat = [p.seen_bound - p.seen_created for p in pods if p.seen_bound and p.seen_created]
    metrics.append(Metric(name="pod_scheduling_latency_s", value=distribution(lat), unit="s",
                          provenance="measured", source="client watch (pod created -> bound)",
                          samples=len(lat)))
    if stack_has_admission:
        aw = [r["admission_wait_s"] for r in rows if r["admission_wait_s"] is not None]
        metrics.append(Metric(name="admission_wait_s", value=distribution(aw), unit="s", provenance="measured",
                              source="admission controller status (1s API resolution)", samples=len(aw)))
    else:
        metrics.append(unavailable("admission_wait_s", "stack has no admission layer", "s"))
    comp = [r["completion_s"] for r in rows if r["completion_s"] is not None]
    metrics.append(
        Metric(name="job_completion_s", value=distribution(comp), unit="s",
               provenance="simulated" if simulated else "measured",
               source="KWOK stage delay (declared duration)" if simulated else "pod watch",
               samples=len(comp),
               reason="durations are simulated by KWOK; this measures scheduling+admission delay plus the "
                      "declared duration, not real compute" if simulated else None)
    )
    starts = [r["job_start"] for r in rows if r["job_start"]]
    first = min(submits.values()) if submits else None
    if starts and first:
        metrics.append(Metric(name="placement_span_s", value=round(max(starts) - first, 4), unit="s",
                              provenance="measured", source="client watch",
                              description="first submit -> last job fully placed"))
        dones = [r["job_done"] for r in rows if r["job_done"]]
        if dones and len(dones) == len(rows):
            metrics.append(Metric(name="makespan_s", value=round(max(dones) - first, 4), unit="s",
                                  provenance="simulated" if simulated else "measured",
                                  source="pod watch"))
    # placement distribution
    pool_of = {n["name"]: n.get("pool", "unknown") for n in nodes}
    placement = Counter(pool_of.get(p.node or "", "unknown") for p in pods if p.node)
    metrics.append(Metric(name="placement_by_pool", value=dict(placement), unit="pods", provenance="measured",
                          source="pod.spec.nodeName"))
    metrics.append(
        Metric(name="nodes_used", value=len({p.node for p in pods if p.node}), unit="nodes",
               provenance="measured", source="pod.spec.nodeName")
    )
    reasons = Counter((p.unschedulable_reason or "")[:120] for p in pods if not p.node and p.unschedulable_reason)
    if reasons:
        metrics.append(Metric(name="unschedulable_reasons", value=dict(reasons.most_common(5)),
                              provenance="measured", source="PodScheduled condition"))
    metrics += gpu_metrics(samples or [], nodes)
    return metrics, rows


def _gpu_snapshot(active: list[PodRecord], pending: list[PodRecord], gpu_nodes: dict[str, dict[str, Any]]):
    alloc: dict[str, float] = defaultdict(float)
    for p in active:
        if p.node in gpu_nodes:
            alloc[p.node] += _qty(p.requests.get(gpu_nodes[p.node].get("gpu_resource", "nvidia.com/gpu")))
    free = {n: g["gpus"] - alloc.get(n, 0) for n, g in gpu_nodes.items()}
    free_total = sum(free.values())
    partial_free = sum(f for n, f in free.items() if 0 < alloc.get(n, 0) < gpu_nodes[n]["gpus"])
    pend = [_qty(p.requests.get("nvidia.com/gpu")) for p in pending]
    pend = [x for x in pend if x]
    min_pending = min(pend) if pend else None
    stranded = sum(f for f in free.values() if min_pending and 0 < f < min_pending)
    return alloc, free_total, partial_free, stranded, len(pend)


def gpu_metrics(samples: list[tuple[float, list[PodRecord]]], nodes: list[dict[str, Any]]) -> list[Metric]:
    """GPU allocation and fragmentation from periodic pod snapshots (DERIVED, not utilization).

    At each sample, *active* pods are those bound and not yet finished.
      allocation_ratio  = sum(active GPU requests) / advertised GPU capacity
      fragmentation     = free GPUs on partially-allocated GPU nodes / all free GPUs
      stranded GPUs     = free GPUs on nodes whose free count < the smallest pending GPU request
    Reported at the peak-allocation sample, plus the mean over samples with pending GPU pods.
    """
    gpu_nodes = {n["name"]: n for n in nodes if n.get("gpus", 0) > 0}
    if not gpu_nodes:
        return [unavailable("gpu_allocation_ratio", "no GPU capacity in topology")]
    if not samples:
        return [unavailable("gpu_allocation_ratio", "no snapshots were collected")]
    total = sum(n["gpus"] for n in gpu_nodes.values())
    best = None
    frag_when_pending: list[float] = []
    for ts, pods in samples:
        active = [p for p in pods if p.node and not p.seen_finished]
        pending = [p for p in pods if not p.node]
        alloc, free_total, partial_free, stranded, npend = _gpu_snapshot(active, pending, gpu_nodes)
        used = sum(alloc.values())
        frag = partial_free / free_total if free_total else 0.0
        if npend:
            frag_when_pending.append(frag)
        if best is None or used > best[1]:
            best = (ts, used, alloc, frag, stranded, npend)
    assert best is not None
    _, used, alloc, frag, stranded, npend = best
    by_model: dict[str, dict[str, float]] = defaultdict(lambda: {"capacity": 0, "allocated": 0})
    for name, n in gpu_nodes.items():
        m = n.get("gpu_model") or "unknown"
        by_model[m]["capacity"] += n["gpus"]
        by_model[m]["allocated"] += alloc.get(name, 0)
    src = f"pod GPU requests vs advertised node capacity, {len(samples)} snapshots, peak-allocation sample"
    note = "NOT utilization: virtual GPUs execute nothing"
    return [
        Metric(name="gpu_capacity", value=total, unit="gpus", provenance="simulated",
               source="KWOK node advertised capacity"),
        Metric(name="gpu_allocated_peak", value=used, unit="gpus", provenance="derived", source=src,
               description=note),
        Metric(name="gpu_allocation_ratio_peak", value=round(used / total, 4), provenance="derived",
               source=src, description=note),
        Metric(name="gpu_fragmentation_at_peak", value=round(frag, 4), provenance="derived", source=src,
               description="free GPUs on partially-allocated nodes / all free GPUs"),
        Metric(name="gpu_stranded_at_peak", value=stranded, unit="gpus", provenance="derived", source=src,
               description="free GPUs unusable by the smallest pending GPU request", samples=npend),
        Metric(name="gpu_fragmentation_mean_while_pending",
               value=round(sum(frag_when_pending) / len(frag_when_pending), 4) if frag_when_pending else None,
               provenance="derived", source=src, samples=len(frag_when_pending)),
        Metric(name="gpu_allocation_by_model_peak", value={k: dict(v) for k, v in by_model.items()},
               provenance="derived", source=src),
    ]
