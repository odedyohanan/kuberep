"""Result honesty of ``observe.scheduling.compute`` from synthetic PodRecord lists (no cluster).

Covers censoring and lower bounds, job-level pending/partial/not-submitted accounting, exclusion of
LIST-observed pods from latency, preemption, simulated-vs-measured provenance and GPU fragmentation.
"""

from __future__ import annotations

import pytest

from kuberep.observe.metrics import Metric
from kuberep.observe.pods import PodRecord
from kuberep.observe.scheduling import GPU_METRICS, _censored_dist, compute, gpu_metrics, gpu_snapshot, per_job
from kuberep.workloads.model import BatchWorkload, Job

T0 = 1000.0


def wl(*jobs: Job) -> BatchWorkload:
    return BatchWorkload(name="t", generator="test", jobs=list(jobs))


def pod(name: str, job: str, *, created: float = T0 + 0.1, bound: float | None = None, finished: float | None = None,
        phase: str | None = None, node: str | None = "n1", deleted: float | None = None,
        disruption: str | None = None, via: str = "watch", bound_via: str | None = None,
        requests: dict[str, str] | None = None, unschedulable: str | None = None) -> PodRecord:
    if phase is None:
        phase = "Succeeded" if finished else ("Running" if bound else "Pending")
    return PodRecord(name=name, job=job, requests=requests or {}, seen_created=created, seen_bound=bound,
                     seen_running=bound, seen_finished=finished, node=node if bound else None, phase=phase,
                     seen_deleted=deleted, disruption_reason=disruption, observed_via=via,
                     bound_via=(bound_via or via) if bound else None, unschedulable_reason=unschedulable)


def metrics_by_name(ms: list[Metric]) -> dict[str, Metric]:
    names = [m.name for m in ms]
    assert len(names) == len(set(names)), f"duplicate metric names: {names}"
    return {m.name: m for m in ms}


def run_compute(workload, submits, pods, *, target="virtual", admission=False, job_times=None, nodes=None,
                end_ts=None, samples=None):
    ms, rows = compute(workload, submits, pods, job_times or {}, nodes or [], target,
                       stack_has_admission=admission, samples=samples, end_ts=end_ts)
    return metrics_by_name(ms), {r["job"]: r for r in rows}


# ------------------------------------------------------------------ censoring


def test_censored_dist_without_censoring_has_no_lower_bound():
    d = _censored_dist([1.0, 2.0, 3.0], [])
    assert d["count"] == 3 and d["censored"] == 0
    assert "lower_bound" not in d


def test_censored_dist_lower_bound_includes_end_of_observation():
    d = _censored_dist([2.0, 4.0, None], [20.0])
    assert d["count"] == 2 and d["p50"] == 2.0 and d["max"] == 4.0
    assert d["censored"] == 1
    # lower_bound is over observed + censored-at-end values: [2, 4, 20]
    assert d["lower_bound"] == {"p50": 4.0, "p95": 20.0, "max": 20.0, "mean": round(26 / 3, 4)}


def test_queue_wait_censors_never_started_jobs_with_lower_bound():
    w = wl(Job(id="a", arrival_s=0), Job(id="b", arrival_s=0), Job(id="c", arrival_s=0))
    submits = {"a": T0, "b": T0, "c": T0}
    pods = [pod("a-0", "a", bound=T0 + 2), pod("b-0", "b", bound=T0 + 4), pod("c-0", "c")]
    m, rows = run_compute(w, submits, pods, end_ts=T0 + 20)
    qw = m["queue_wait_s"]
    assert qw.value["count"] == 2 and qw.value["censored"] == 1
    assert qw.samples == 2
    assert qw.value["max"] == 4.0
    assert qw.value["lower_bound"]["max"] == 20.0
    assert qw.reason and "censored" in qw.reason
    assert rows["c"]["queue_wait_s"] is None and rows["c"]["status"] == "pending"
    # nothing completed: completion is fully censored, lower bound is end - submit for all three
    jc = m["job_completion_s"]
    assert jc.value["count"] == 0 and jc.value["censored"] == 3
    assert jc.value["lower_bound"]["p50"] == 20.0


def test_censored_stack_cannot_look_faster_via_lower_bound():
    """Stack X leaves the slow job pending; its observed p50 looks better but lower_bound does not."""
    w = wl(Job(id="a", arrival_s=0), Job(id="b", arrival_s=0))
    submits = {"a": T0, "b": T0}
    fast_but_censored, _ = run_compute(w, submits, [pod("a-0", "a", bound=T0 + 1), pod("b-0", "b")], end_ts=T0 + 60)
    honest, _ = run_compute(w, submits, [pod("a-0", "a", bound=T0 + 1), pod("b-0", "b", bound=T0 + 30)],
                            end_ts=T0 + 60)
    assert fast_but_censored["queue_wait_s"].value["max"] < honest["queue_wait_s"].value["max"]
    assert fast_but_censored["queue_wait_s"].value["lower_bound"]["max"] >= honest["queue_wait_s"].value["max"]


def test_admission_wait_censored_or_unavailable():
    from kuberep.scheduling.base import JobTimes

    w = wl(Job(id="a", arrival_s=0), Job(id="b", arrival_s=0))
    submits = {"a": T0, "b": T0}
    jt = {"a": JobTimes(admitted=T0 + 1.5, admission_source="client watch of Workload")}
    m, _ = run_compute(w, submits, [], admission=True, job_times=jt, end_ts=T0 + 10)
    aw = m["admission_wait_s"]
    assert aw.provenance == "measured"
    assert aw.value["count"] == 1 and aw.value["p50"] == 1.5 and aw.value["censored"] == 1
    assert aw.value["lower_bound"]["max"] == 10.0
    assert aw.source == "client watch of Workload"
    m2, _ = run_compute(w, submits, [], admission=False, job_times=jt)
    assert m2["admission_wait_s"].provenance == "unavailable"
    assert m2["admission_wait_s"].value is None
    assert m2["admission_wait_s"].reason == "stack has no admission layer"


# --------------------------------------------------------- job-level accounting


def test_pending_vs_not_submitted_vs_partial():
    w = wl(Job(id="run", arrival_s=0), Job(id="pend", arrival_s=0), Job(id="part", arrival_s=0, replicas=2),
           Job(id="never", arrival_s=5), Job(id="suspended", arrival_s=0))
    submits = {"run": T0, "pend": T0, "part": T0, "suspended": T0}  # 'never' was not submitted
    pods = [pod("run-0", "run", bound=T0 + 1),
            pod("pend-0", "pend", unschedulable="0/3 nodes are available: insufficient cpu"),
            pod("part-0", "part", bound=T0 + 1), pod("part-1", "part")]
    # 'suspended' (e.g. a Kueue job held without pods) has no pod records at all
    m, rows = run_compute(w, submits, pods, end_ts=T0 + 30)
    assert {j: r["status"] for j, r in rows.items()} == {
        "run": "running", "pend": "pending", "part": "partial", "never": "not-submitted", "suspended": "pending"}
    assert m["jobs_submitted"].value == 4
    assert m["jobs_started"].value == 1
    assert m["jobs_pending_at_end"].value == 3  # pend + part + suspended
    assert m["partial_placements_at_end"].value == 1
    assert m["jobs_not_submitted"].value == 1
    assert m["jobs_completed"].value == 0 and m["jobs_failed"].value == 0
    assert m["unschedulable_reasons"].value == {"0/3 nodes are available: insufficient cpu": 1}
    # the not-submitted job is excluded from queue-wait censoring (it has no submit time)
    assert m["queue_wait_s"].value["count"] + m["queue_wait_s"].value["censored"] == 4
    assert m["makespan_s"].provenance == "unavailable" and m["makespan_s"].value is None


def test_placement_span_unavailable_when_nothing_placed():
    w = wl(Job(id="a", arrival_s=0))
    m, _ = run_compute(w, {"a": T0}, [pod("a-0", "a")], end_ts=T0 + 5)
    assert m["placement_span_s"].provenance == "unavailable"
    assert m["placement_span_s"].reason == "no job was placed"


def test_failed_pod_marks_job_failed():
    w = wl(Job(id="a", arrival_s=0))
    m, rows = run_compute(w, {"a": T0}, [pod("a-0", "a", bound=T0 + 1, finished=T0 + 3, phase="Failed")])
    assert rows["a"]["status"] == "failed"
    assert m["jobs_failed"].value == 1 and m["jobs_completed"].value == 0
    assert m["job_completion_s"].value["censored"] == 1


# --------------------------------------------------------- pod scheduling latency


def test_pod_scheduling_latency_excludes_list_observed_pods_and_bindings():
    w = wl(Job(id="a", arrival_s=0, replicas=3))
    pods = [
        pod("precise", "a", created=T0 + 1, bound=T0 + 1.25),
        pod("first-seen-on-list", "a", created=T0 + 1, bound=T0 + 1, via="list"),
        # K-CODE-03: created seen by the watch, binding first seen on a relist 40 s later
        pod("bound-on-relist", "a", created=T0 + 1, bound=T0 + 41, via="watch", bound_via="list"),
    ]
    m, _ = run_compute(w, {"a": T0}, pods)
    lat = m["pod_scheduling_latency_s"]
    assert lat.value["count"] == 1 and lat.samples == 1
    assert lat.value["max"] == 0.25
    assert lat.reason is not None and lat.reason.startswith("2 pod(s) excluded")
    assert lat.provenance == "measured"


def test_unbound_watch_pod_is_not_counted_as_excluded():
    w = wl(Job(id="a", arrival_s=0, replicas=2))
    m, _ = run_compute(w, {"a": T0}, [pod("p0", "a", bound=T0 + 1), pod("p1", "a")])
    lat = m["pod_scheduling_latency_s"]
    assert lat.value["count"] == 1
    assert lat.reason is None


# --------------------------------------------------------------- preemption


def test_preempted_pods_do_not_complete_fail_or_start_a_job():
    w = wl(Job(id="g", arrival_s=0, replicas=2), Job(id="s", arrival_s=0))
    pods = [
        # gang job: one pod bound, the other was bound then preempted -> job never fully placed
        pod("g-0", "g", bound=T0 + 1),
        pod("g-1", "g", bound=T0 + 1, finished=T0 + 5, phase="Failed", disruption="PreemptionByScheduler"),
        # single job: preempted pod failed, replacement still pending
        pod("s-0", "s", bound=T0 + 1, finished=T0 + 5, phase="Failed", disruption="PreemptionByScheduler"),
        pod("s-1", "s"),
    ]
    nodes = [{"name": "n1", "pool": "batch", "gpus": 0}]
    m, rows = run_compute(w, {"g": T0, "s": T0}, pods, nodes=nodes, end_ts=T0 + 10)
    assert rows["g"]["status"] == "partial" and rows["g"]["job_start"] is None
    assert rows["s"]["status"] == "pending"
    assert m["jobs_failed"].value == 0
    assert m["jobs_started"].value == 0
    assert m["jobs_completed"].value == 0
    assert m["pods_preempted"].value == 2
    assert m["placement_by_pool"].value == {"batch": 1}  # only the non-preempted bound pod


def test_preempted_then_replaced_job_completes():
    w = wl(Job(id="s", arrival_s=0))
    pods = [pod("s-0", "s", bound=T0 + 1, finished=T0 + 2, phase="Failed", disruption="PreemptionByScheduler"),
            pod("s-1", "s", bound=T0 + 3, finished=T0 + 13)]
    m, rows = run_compute(w, {"s": T0}, pods)
    assert rows["s"]["status"] == "completed"
    assert rows["s"]["queue_wait_s"] == 3.0  # start = replacement bind, not the preempted pod
    assert rows["s"]["completion_s"] == 13.0
    assert m["jobs_failed"].value == 0 and m["pods_preempted"].value == 1


def test_deleted_unfinished_pod_is_not_a_completion():
    w = wl(Job(id="a", arrival_s=0))
    m, rows = run_compute(w, {"a": T0}, [pod("a-0", "a", bound=T0 + 1, deleted=T0 + 4, phase="Running")],
                          end_ts=T0 + 10)
    assert rows["a"]["job_done"] is None
    assert rows["a"]["pods_bound_now"] == 0  # deleted pods hold no resources
    assert m["jobs_completed"].value == 0
    assert m["job_completion_s"].value["censored"] == 1


# ------------------------------------------------------------- provenance


@pytest.mark.parametrize(("target", "expected"), [("virtual", "simulated"), ("real", "measured")])
def test_completion_provenance_follows_target(target, expected):
    w = wl(Job(id="a", arrival_s=0), Job(id="b", arrival_s=1))
    submits = {"a": T0, "b": T0 + 1}
    pods = [pod("a-0", "a", bound=T0 + 1, finished=T0 + 11), pod("b-0", "b", bound=T0 + 2, finished=T0 + 22)]
    m, _ = run_compute(w, submits, pods, target=target)
    for name in ("jobs_completed", "job_completion_s", "makespan_s"):
        assert m[name].provenance == expected, name
    assert m["jobs_completed"].value == 2
    assert m["makespan_s"].value == 22.0
    assert m["placement_span_s"].value == 2.0
    # placement and queueing are always measured, even on virtual nodes
    assert m["queue_wait_s"].provenance == "measured"
    assert m["jobs_started"].provenance == "measured"
    if target == "virtual":
        assert "simulated" in (m["job_completion_s"].reason or "")
    else:
        assert m["job_completion_s"].reason is None


# ------------------------------------------------------------------- GPU

GPU = "nvidia.com/gpu"


def gpu_node(name: str, gpus: int = 8, cpu: str = "32", memory: str = "128Gi", model: str | None = "A100") -> dict:
    return {"name": name, "pool": "gpu", "gpus": gpus, "gpu_resource": GPU, "gpu_model": model,
            "allocatable": {"cpu": cpu, "memory": memory, GPU: str(gpus)}}


def gpu_pod(name: str, job: str, gpus: int, node: str | None, *, cpu: str = "1", memory: str = "1Gi",
            bound: float = T0 + 1, finished: float | None = None) -> PodRecord:
    req = {"cpu": cpu, "memory": memory, **({GPU: str(gpus)} if gpus else {})}
    if node is None:
        return pod(name, job, requests=req)
    return pod(name, job, bound=bound, finished=finished, node=node, requests=req)


def test_gpu_snapshot_fragmentation_against_reference_gpus():
    nodes = {"n1": gpu_node("n1"), "n2": gpu_node("n2")}
    pods = [gpu_pod("a-0", "a", 6, "n1")]
    ref = Job(id="b", arrival_s=0, gpus=4, cpu="1", memory="1Gi")
    s = gpu_snapshot(pods, nodes, ref)
    assert s["used"] == 6 and s["free_total"] == 10
    assert s["unusable"] == 2  # n1 has 2 free < 4
    assert s["fragmentation"] == 0.2
    # a reference that fits everywhere leaves nothing stranded
    assert gpu_snapshot(pods, nodes, Job(id="x", arrival_s=0, gpus=1))["fragmentation"] == 0.0
    # no reference: nothing is judged unusable
    assert gpu_snapshot(pods, nodes, None)["unusable"] == 0


def test_gpu_snapshot_cpu_memory_co_feasibility():
    """Free GPUs on a node whose CPU (or memory) is exhausted are stranded."""
    nodes = {"n1": gpu_node("n1", cpu="8"), "n2": gpu_node("n2", memory="16Gi")}
    pods = [gpu_pod("cpu-hog", "h", 0, "n1", cpu="7"), gpu_pod("mem-hog", "m", 0, "n2", memory="15Gi")]
    ref = Job(id="r", arrival_s=0, gpus=1, cpu="2", memory="2Gi")
    s = gpu_snapshot(pods, nodes, ref)
    assert s["free_total"] == 16 and s["used"] == 0
    assert s["unusable"] == 16 and s["fragmentation"] == 1.0
    # a reference that needs little CPU/memory fits again
    small = Job(id="r", arrival_s=0, gpus=1, cpu="500m", memory="512Mi")
    assert gpu_snapshot(pods, nodes, small)["fragmentation"] == 0.0


def test_gpu_snapshot_ignores_finished_deleted_and_non_gpu_node_pods():
    nodes = {"n1": gpu_node("n1")}
    pods = [gpu_pod("done", "a", 4, "n1", finished=T0 + 5),
            pod("gone", "b", bound=T0 + 1, deleted=T0 + 2, node="n1", requests={GPU: "4"}),
            gpu_pod("elsewhere", "c", 4, "cpu-node")]
    s = gpu_snapshot(pods, nodes, Job(id="r", arrival_s=0, gpus=8))
    assert s["used"] == 0 and s["free_total"] == 8 and s["fragmentation"] == 0.0


def test_gpu_metrics_peak_mean_and_reference_selection():
    nodes = [gpu_node("n1"), gpu_node("n2", model=None), {"name": "c1", "pool": "cpu", "gpus": 0}]
    w = wl(Job(id="a", arrival_s=0, gpus=6), Job(id="b", arrival_s=0, gpus=4))
    submits = {"a": T0, "b": T0}
    a_run = gpu_pod("a-0", "a", 6, "n1")
    a_done = gpu_pod("a-0", "a", 6, "n1", finished=T0 + 12)
    b_wait = gpu_pod("b-0", "b", 4, None)
    b_run = gpu_pod("b-0", "b", 4, "n2", bound=T0 + 13)
    samples = [
        (T0 + 10, [a_run, b_wait]),   # first sample: not weighted (no previous interval); frag 2/10
        (T0 + 11, [a_run, b_wait]),   # pending, frag 0.2, dt 1
        (T0 + 12, [a_done, b_wait]),  # pending, all 16 free and usable, frag 0, dt 1
        (T0 + 14, [a_done, b_run]),   # nothing pending: not part of the mean
    ]
    m = metrics_by_name(gpu_metrics(samples, nodes, w, submits))
    assert set(m) == set(GPU_METRICS)
    assert m["gpu_capacity"].value == 16 and m["gpu_capacity"].provenance == "simulated"
    # peak = first snapshot with the most GPUs allocated (t=10, 6 GPUs)
    assert m["gpu_allocated_peak"].value == 6
    assert m["gpu_allocation_ratio_peak"].value == 0.375
    assert m["gpu_fragmentation_at_peak"].value == 0.2
    assert m["gpu_stranded_at_peak"].value == 2 and m["gpu_stranded_at_peak"].samples == 1
    assert m["gpu_fragmentation_mean_while_pending"].value == 0.1
    assert m["gpu_fragmentation_mean_while_pending"].provenance == "derived"
    assert m["gpu_allocation_by_model_peak"].value == {"A100": {"capacity": 8, "allocated": 6},
                                                       "unknown": {"capacity": 8, "allocated": 0}}
    for name in GPU_METRICS[1:]:
        assert m[name].provenance == "derived", name
    assert "NOT utilization" in m["gpu_allocated_peak"].description


def test_gpu_reference_is_smallest_pending_request_not_smallest_in_workload():
    """With only the 6-GPU job pending, 4 free GPUs are stranded even though a 4-GPU job exists."""
    nodes = [gpu_node("n1"), gpu_node("n2")]
    w = wl(Job(id="small", arrival_s=0, gpus=4), Job(id="big", arrival_s=0, gpus=6), Job(id="big2", arrival_s=0, gpus=6))
    submits = {"small": T0, "big": T0, "big2": T0}
    pods = [gpu_pod("small-0", "small", 4, "n1"), gpu_pod("big-0", "big", 6, "n2"), gpu_pod("big2-0", "big2", 6, None)]
    m = metrics_by_name(gpu_metrics([(T0 + 5, pods)], nodes, w, submits))
    # free: n1 4, n2 2; reference = 6 -> nothing usable
    assert m["gpu_fragmentation_at_peak"].value == 1.0
    assert m["gpu_stranded_at_peak"].value == 6


def test_gpu_pending_demand_counts_jobs_without_pods_and_ignores_future_submits():
    """Suspended (Kueue) jobs without pods are pending demand; jobs submitted after the sample are not."""
    nodes = [gpu_node("n1")]
    w = wl(Job(id="run", arrival_s=0, gpus=6), Job(id="susp", arrival_s=0, gpus=4), Job(id="later", arrival_s=0, gpus=1))
    submits = {"run": T0, "susp": T0, "later": T0 + 100}
    m = metrics_by_name(gpu_metrics([(T0 + 5, [gpu_pod("run-0", "run", 6, "n1")])], nodes, w, submits))
    assert m["gpu_stranded_at_peak"].samples == 1  # only 'susp'; 'later' not yet submitted
    assert m["gpu_fragmentation_at_peak"].value == 1.0  # 2 free < 4


def test_gpu_metrics_unavailable_without_capacity_or_samples():
    w = wl(Job(id="a", arrival_s=0, gpus=1))
    no_gpu = gpu_metrics([(T0, [])], [{"name": "c", "gpus": 0}], w, {"a": T0})
    assert [m.name for m in no_gpu] == GPU_METRICS
    assert all(m.provenance == "unavailable" and m.reason == "no GPU capacity in topology" for m in no_gpu)
    no_samples = gpu_metrics([], [gpu_node("n1")], w, {"a": T0})
    assert all(m.provenance == "unavailable" and m.reason == "no snapshots were collected" for m in no_samples)


def test_gpu_mean_unavailable_when_nothing_pending():
    nodes = [gpu_node("n1")]
    w = wl(Job(id="a", arrival_s=0, gpus=2))
    p = gpu_pod("a-0", "a", 2, "n1")
    m = metrics_by_name(gpu_metrics([(T0 + 1, [p]), (T0 + 2, [p])], nodes, w, {"a": T0}))
    mean = m["gpu_fragmentation_mean_while_pending"]
    assert mean.value is None and mean.provenance == "unavailable"
    assert mean.reason == "no GPU demand was pending during sampling"


def test_compute_emits_every_documented_metric_once():
    w = wl(Job(id="a", arrival_s=0))
    m, _ = run_compute(w, {"a": T0}, [pod("a-0", "a", bound=T0 + 1, finished=T0 + 2)])
    expected = {"jobs_submitted", "jobs_started", "jobs_completed", "jobs_failed", "jobs_pending_at_end",
                "jobs_not_submitted", "partial_placements_at_end", "pods_preempted", "queue_wait_s",
                "pod_scheduling_latency_s", "admission_wait_s", "job_completion_s", "placement_span_s",
                "makespan_s", "placement_by_pool", "nodes_used", "unschedulable_reasons", *GPU_METRICS}
    assert set(m) == expected


def test_per_job_rows_are_in_workload_order_with_queue_wait():
    w = wl(Job(id="z", arrival_s=0), Job(id="a", arrival_s=1))
    rows = per_job(w, {"z": T0, "a": T0 + 1}, [pod("a-0", "a", bound=T0 + 3.5)], {})
    assert [r["job"] for r in rows] == ["z", "a"]
    assert rows[1]["queue_wait_s"] == 2.5 and rows[0]["queue_wait_s"] is None


def test_preempted_gpu_pod_leaves_pending_demand():
    nodes = [gpu_node("n1", gpus=2)]
    w = wl(Job(id="g", arrival_s=0, gpus=4))
    preempted = gpu_pod("g-0", "g", 4, "n1", finished=T0 + 2)
    preempted.phase, preempted.disruption_reason = "Failed", "PreemptionByScheduler"
    m = metrics_by_name(gpu_metrics([(T0 + 3, [preempted, gpu_pod("g-1", "g", 4, None)])], nodes, w, {"g": T0}))
    assert m["gpu_stranded_at_peak"].samples == 1  # the replacement still needs a 4-GPU slot
    assert m["gpu_fragmentation_at_peak"].value == 1.0  # 2 free < 4


def test_queue_wait_does_not_present_relist_stamped_binding_as_precise():
    w = wl(Job(id="a", arrival_s=0))
    # submitted at T0, created seen by the watch, binding only seen on a relist 40 s later
    pods = [pod("a-0", "a", created=T0 + 0.1, bound=T0 + 40, via="watch", bound_via="list")]
    m, _ = run_compute(w, {"a": T0}, pods, end_ts=T0 + 50)
    qw = m["queue_wait_s"]
    assert qw.value["count"] == 0 or "LIST" in (qw.reason or "")
