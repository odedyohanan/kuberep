"""Scheduling metrics computed from observed pod records.

Definitions are identical across stacks (caveats in ``kuberep.compare.METRIC_CAVEATS`` and in comparison reports):

  submit            client time the job object's create request was sent (measured)
  admitted          stack admission time, if the stack has an admission layer (Kueue)
  job_start         client time the job first had all replicas bound (non-preempted pods)
  queue_wait        job_start - submit (admission + queueing + scheduling + gang waiting)
  pod_sched_latency pod observed bound - pod observed created (watch-observed pods only)
  job_completion    last replica observed Succeeded - submit; *simulated* on KWOK nodes

Censoring: a job that never started has no queue wait. Distributions therefore report
``censored`` (jobs without a value) and a ``lower_bound`` variant that uses the end of observation
for censored jobs, so a stack that leaves hard jobs pending cannot look better.

Pending demand is defined per canonical job (submitted and not fully bound), independent of
whether pods exist - Kueue holds suspended Jobs without pods; Volcano/default create Pending pods.

GPU metrics are DERIVED from requests vs advertised capacity, never utilization. Fragmentation is
defined against a reference request R (the smallest pending GPU request per pod at that sample;
if nothing GPU is pending, the smallest GPU request in the workload):
  usable(node)  = node can host one more R-sized pod (free GPUs >= R AND free cpu/memory fit R's pod)
  fragmentation = free GPUs on nodes that are not usable / all free GPUs
Reported as the time-weighted mean while GPU demand is pending, and at the peak-allocation sample.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from typing import Any

from ..scheduling.base import JobTimes
from ..workloads.model import BatchWorkload, Job
from .metrics import Metric, distribution, unavailable
from .pods import PodRecord

GPU_METRICS = [
    "gpu_capacity", "gpu_allocated_peak", "gpu_allocation_ratio_peak", "gpu_fragmentation_at_peak",
    "gpu_fragmentation_mean_while_pending", "gpu_stranded_at_peak", "gpu_allocation_by_model_peak",
]


def _qty(v: str | None) -> float:
    if not v:
        return 0.0
    from kubernetes.utils.quantity import parse_quantity

    return float(parse_quantity(v))


def _effective_pods(ps: list[PodRecord]) -> list[PodRecord]:
    """Pods that count toward a job's progress: not preempted/evicted."""
    return [p for p in ps if not p.preempted]


def job_start_time(job: Job, ps: list[PodRecord]) -> float | None:
    bound = sorted(p.seen_bound for p in _effective_pods(ps) if p.seen_bound)
    return bound[job.replicas - 1] if len(bound) >= job.replicas else None


def job_done_time(job: Job, ps: list[PodRecord]) -> float | None:
    done = sorted(p.seen_finished for p in ps if p.seen_finished and p.phase == "Succeeded")
    return done[job.replicas - 1] if len(done) >= job.replicas else None


def by_job(pods: list[PodRecord]) -> dict[str, list[PodRecord]]:
    out: dict[str, list[PodRecord]] = defaultdict(list)
    for p in pods:
        if p.job:
            out[p.job].append(p)
    return out


def per_job(workload: BatchWorkload, submits: dict[str, float], pods: list[PodRecord],
            job_times: dict[str, JobTimes]) -> list[dict[str, Any]]:
    groups = by_job(pods)
    rows = []
    for j in workload.jobs:
        ps = groups.get(j.id, [])
        sub = submits.get(j.id)
        start = job_start_time(j, ps)
        done = job_done_time(j, ps)
        jt = job_times.get(j.id, JobTimes())
        failed = any(p.phase == "Failed" and not p.preempted for p in ps)
        bound_now = sum(1 for p in _effective_pods(ps) if p.active)
        if sub is None:
            status = "not-submitted"
        elif done:
            status = "completed"
        elif failed:
            status = "failed"
        elif start:
            status = "running"
        elif any(p.node for p in _effective_pods(ps)):
            status = "partial"
        else:
            status = "pending"
        rows.append({
            "job": j.id, "class": j.workload_class, "replicas": j.replicas, "gpus_per_pod": j.gpus,
            "arrival_s": j.arrival_s, "submitted": sub, "admitted": jt.admitted,
            "admission_source": jt.admission_source, "admitted_server": jt.admitted_server,
            "pods_observed": len(ps), "pods_bound_now": bound_now,
            "pods_preempted": sum(1 for p in ps if p.preempted),
            "job_start": start, "job_done": done,
            "queue_wait_s": round(start - sub, 4) if start and sub else None,
            "admission_wait_s": round(jt.admitted - sub, 4) if jt.admitted and sub else None,
            "completion_s": round(done - sub, 4) if done and sub else None,
            "nodes": sorted({p.node for p in ps if p.node}),
            "status": status,
        })
    return rows


def _censored_dist(values: list[float | None], lower_bounds: list[float]) -> dict[str, Any]:
    d: dict[str, Any] = distribution([v for v in values if v is not None])
    d["censored"] = sum(1 for v in values if v is None)
    if d["censored"]:
        lb = distribution([v for v in values if v is not None] + lower_bounds)
        d["lower_bound"] = {k: lb[k] for k in ("p50", "p95", "max", "mean")}
    return d


def compute(
    workload: BatchWorkload,
    submits: dict[str, float],
    pods: list[PodRecord],
    job_times: dict[str, JobTimes],
    nodes: list[dict[str, Any]],
    target: str,
    stack_has_admission: bool,
    samples: list[tuple[float, list[PodRecord]]] | None = None,
    end_ts: float | None = None,
) -> tuple[list[Metric], list[dict[str, Any]]]:
    rows = per_job(workload, submits, pods, job_times)
    end_ts = end_ts or max([p.seen_finished or p.seen_bound or 0 for p in pods] + list(submits.values()) + [0])
    simulated = target == "virtual"
    sub_rows = [r for r in rows if r["submitted"]]
    m: list[Metric] = []
    count = lambda st: sum(1 for r in rows if r["status"] in st)  # noqa: E731
    m.append(Metric(name="jobs_submitted", value=len(sub_rows), provenance="measured", source="kuberep"))
    m.append(Metric(name="jobs_started", value=sum(1 for r in rows if r["job_start"]), provenance="measured",
                    source="pod watch", description="jobs whose replicas were all bound at some point"))
    m.append(Metric(name="jobs_completed", value=count({"completed"}),
                    provenance="simulated" if simulated else "measured",
                    source="KWOK pod-complete stage" if simulated else "pod watch"))
    m.append(Metric(name="jobs_failed", value=count({"failed"}), provenance="measured", source="pod phase"))
    m.append(Metric(name="jobs_pending_at_end", value=count({"pending", "partial"}), provenance="measured",
                    source="pod watch", description="submitted jobs never fully placed (job-level, stack independent)"))
    m.append(Metric(name="jobs_not_submitted", value=count({"not-submitted"}), provenance="measured",
                    source="kuberep", description="workload jobs never submitted (run stopped or timed out first)"))
    m.append(Metric(name="partial_placements_at_end", value=count({"partial"}), provenance="measured",
                    source="pod watch", description="jobs with some but not all pods bound (gang indicator)"))
    m.append(Metric(name="pods_preempted", value=sum(1 for p in pods if p.preempted), unit="pods",
                    provenance="measured", source="DisruptionTarget pod condition"))
    qw = [r["queue_wait_s"] for r in sub_rows]
    qlb = [end_ts - r["submitted"] for r in sub_rows if r["queue_wait_s"] is None]
    relisted = sorted({p.job for p in pods if p.job and p.bound_via == "list"})
    qreasons = []
    if qlb:
        qreasons.append("censored jobs never started; lower_bound uses end of observation for them")
    if relisted:
        qreasons.append(f"{len(relisted)} job(s) had a binding first seen via LIST after a watch gap; "
                        "their queue wait is an upper bound")
    m.append(Metric(name="queue_wait_s", value=_censored_dist(qw, qlb), unit="s", provenance="measured",
                    source="client watch (submit -> all replicas bound)", samples=len([q for q in qw if q is not None]),
                    reason="; ".join(qreasons) or None))
    # Only pods whose creation AND binding were seen as watch events: a binding first seen on a relist
    # (watch gap) carries the relist time, which is only an upper bound.
    precise = [p for p in pods if p.observed_via == "watch" and p.bound_via in ("watch", None)]
    lat = [p.seen_bound - p.seen_created for p in precise if p.seen_bound and p.seen_created]
    excluded = len(pods) - len(precise)
    m.append(Metric(name="pod_scheduling_latency_s", value=distribution(lat), unit="s", provenance="measured",
                    source="client watch (pod created -> bound)", samples=len(lat),
                    reason=f"{excluded} pod(s) excluded: creation or binding first seen via LIST (imprecise timing)"
                    if excluded else None))
    if stack_has_admission:
        aw = [r["admission_wait_s"] for r in sub_rows]
        alb = [end_ts - r["submitted"] for r in sub_rows if r["admission_wait_s"] is None]
        srcs = sorted({r["admission_source"] for r in sub_rows if r["admission_source"]})
        m.append(Metric(name="admission_wait_s", value=_censored_dist(aw, alb), unit="s", provenance="measured",
                        source=", ".join(srcs) or "stack admission state",
                        samples=len([a for a in aw if a is not None])))
    else:
        m.append(unavailable("admission_wait_s", "stack has no admission layer", "s"))
    comp = [r["completion_s"] for r in sub_rows]
    clb = [end_ts - r["submitted"] for r in sub_rows if r["completion_s"] is None]
    m.append(Metric(
        name="job_completion_s", value=_censored_dist(comp, clb), unit="s",
        provenance="simulated" if simulated else "measured",
        source="KWOK stage delays (declared duration)" if simulated else "pod watch",
        samples=len([c for c in comp if c is not None]),
        reason=("simulated: = queue wait + declared duration (KWOK create/ready delays pinned to 0) "
                "+ KWOK controller processing; no compute executed") if simulated else None))
    starts = [r["job_start"] for r in rows if r["job_start"]]
    first = min(submits.values()) if submits else None
    m.append(Metric(name="placement_span_s", value=round(max(starts) - first, 4) if starts and first else None,
                    unit="s", provenance="measured" if starts else "unavailable", source="client watch",
                    description="first submit -> last job fully placed",
                    reason=None if starts else "no job was placed"))
    dones = [r["job_done"] for r in rows if r["job_done"]]
    all_done = bool(rows) and len(dones) == len(rows)
    m.append(Metric(name="makespan_s", value=round(max(dones) - first, 4) if all_done and first else None,
                    unit="s", provenance=("simulated" if simulated else "measured") if all_done else "unavailable",
                    source="pod watch", reason=None if all_done else "not all jobs completed"))
    pool_of = {n["name"]: n.get("pool", "unknown") for n in nodes}
    placement = Counter(pool_of.get(p.node or "", "unknown") for p in pods if p.node and not p.preempted)
    m.append(Metric(name="placement_by_pool", value=dict(placement), unit="pods", provenance="measured",
                    source="pod.spec.nodeName"))
    m.append(Metric(name="nodes_used", value=len({p.node for p in pods if p.node}), unit="nodes",
                    provenance="measured", source="pod.spec.nodeName"))
    reasons = Counter((p.unschedulable_reason or "")[:120] for p in pods if not p.node and p.unschedulable_reason)
    m.append(Metric(name="unschedulable_reasons", value=dict(reasons.most_common(5)), provenance="measured",
                    source="PodScheduled condition"))
    m += gpu_metrics(samples or [], nodes, workload, submits)
    return m, rows


# ---------------------------------------------------------------------------- GPU


def _pending_gpu_requests(workload: BatchWorkload, submits: dict[str, float], pods: list[PodRecord],
                          ts: float) -> list[Job]:
    """Canonical GPU jobs submitted by ``ts`` that are not fully bound (one entry per missing pod)."""
    groups = by_job(pods)
    out: list[Job] = []
    for j in workload.jobs:
        if not j.gpus or j.id not in submits or submits[j.id] > ts:
            continue
        bound = sum(1 for p in _effective_pods(groups.get(j.id, [])) if p.node)
        out += [j] * max(0, j.replicas - bound)
    return out


def gpu_snapshot(pods: list[PodRecord], gpu_nodes: dict[str, dict[str, Any]], ref: Job | None) -> dict[str, Any]:
    alloc: dict[str, float] = defaultdict(float)
    cpu: dict[str, float] = defaultdict(float)
    mem: dict[str, float] = defaultdict(float)
    for p in pods:
        if p.active and p.node in gpu_nodes:
            n = gpu_nodes[p.node]
            alloc[p.node] += _qty(p.requests.get(n["gpu_resource"]))
            cpu[p.node] += _qty(p.requests.get("cpu"))
            mem[p.node] += _qty(p.requests.get("memory"))
    free = {n: g["gpus"] - alloc.get(n, 0) for n, g in gpu_nodes.items()}
    free_total = sum(free.values())
    unusable = 0.0
    if ref is not None:
        for name, f in free.items():
            if f <= 0:
                continue
            n = gpu_nodes[name]
            fits = (f >= ref.gpus
                    and _qty(n["allocatable"].get("cpu")) - cpu[name] >= _qty(ref.cpu)
                    and _qty(n["allocatable"].get("memory")) - mem[name] >= _qty(ref.memory))
            if not fits:
                unusable += f
    return {"alloc": dict(alloc), "used": sum(alloc.values()), "free_total": free_total, "unusable": unusable,
            "fragmentation": round(unusable / free_total, 4) if free_total else 0.0}


def gpu_metrics(samples: list[tuple[float, list[PodRecord]]], nodes: list[dict[str, Any]],
                workload: BatchWorkload, submits: dict[str, float]) -> list[Metric]:
    gpu_nodes = {n["name"]: n for n in nodes if n.get("gpus", 0) > 0}
    if not gpu_nodes:
        return [unavailable(name, "no GPU capacity in topology") for name in GPU_METRICS]
    if not samples:
        return [unavailable(name, "no snapshots were collected") for name in GPU_METRICS]
    gpu_jobs = [j for j in workload.jobs if j.gpus]
    default_ref = min(gpu_jobs, key=lambda j: (j.gpus, _qty(j.cpu), _qty(j.memory))) if gpu_jobs else None
    total = sum(n["gpus"] for n in gpu_nodes.values())
    best: tuple[float, dict[str, Any], int] | None = None
    weighted, weight = 0.0, 0.0
    prev_ts: float | None = None
    for ts, pods in samples:
        pending = _pending_gpu_requests(workload, submits, pods, ts)
        ref = min(pending, key=lambda j: (j.gpus, _qty(j.cpu), _qty(j.memory))) if pending else default_ref
        snap = gpu_snapshot(pods, gpu_nodes, ref)
        if pending and prev_ts is not None:
            dt = ts - prev_ts
            weighted += snap["fragmentation"] * dt
            weight += dt
        prev_ts = ts
        if best is None or snap["used"] > best[1]["used"]:
            best = (ts, snap, len(pending))
    assert best is not None
    _, snap, npend = best
    by_model: dict[str, dict[str, float]] = defaultdict(lambda: {"capacity": 0, "allocated": 0})
    for name, n in gpu_nodes.items():
        mdl = n.get("gpu_model") or "unknown"
        by_model[mdl]["capacity"] += n["gpus"]
        by_model[mdl]["allocated"] += snap["alloc"].get(name, 0)
    src = f"pod GPU requests vs advertised node capacity; {len(samples)} snapshots (samples.jsonl)"
    note = "NOT utilization: virtual GPUs execute nothing"
    return [
        Metric(name="gpu_capacity", value=total, unit="gpus", provenance="simulated",
               source="KWOK node advertised capacity"),
        Metric(name="gpu_allocated_peak", value=snap["used"], unit="gpus", provenance="derived", source=src,
               description=note),
        Metric(name="gpu_allocation_ratio_peak", value=round(snap["used"] / total, 4), provenance="derived",
               source=src, description=note),
        Metric(name="gpu_fragmentation_at_peak", value=snap["fragmentation"], provenance="derived", source=src,
               description="free GPUs on nodes unable to host the reference GPU request / all free GPUs"),
        Metric(name="gpu_fragmentation_mean_while_pending",
               value=round(weighted / weight, 4) if weight else None,
               provenance="derived" if weight else "unavailable", source=src,
               reason=None if weight else "no GPU demand was pending during sampling"),
        Metric(name="gpu_stranded_at_peak", value=snap["unusable"], unit="gpus", provenance="derived", source=src,
               description="free GPUs unusable by the reference request", samples=npend),
        Metric(name="gpu_allocation_by_model_peak", value={k: dict(v) for k, v in by_model.items()},
               provenance="derived", source=src),
    ]


def samples_rows(samples: list[tuple[float, list[PodRecord]]], nodes: list[dict[str, Any]],
                 workload: BatchWorkload, submits: dict[str, float]) -> list[dict[str, Any]]:
    """Compact per-sample records persisted as samples.jsonl so derived metrics can be recomputed."""
    gpu_nodes = {n["name"]: n for n in nodes if n.get("gpus", 0) > 0}
    rows = []
    for ts, pods in samples:
        pending = _pending_gpu_requests(workload, submits, pods, ts) if gpu_nodes else []
        rows.append({
            "ts": round(ts, 3),
            "active_pods": sum(1 for p in pods if p.active),
            "pending_pods": sum(1 for p in pods if not p.node and p.seen_deleted is None),
            "pending_gpu_pod_requests": [j.gpus for j in pending],
            "gpu_alloc_by_node": gpu_snapshot(pods, gpu_nodes, None)["alloc"] if gpu_nodes else {},
        })
    return rows
