"""Kueue adapter: stack objects derived from topology, rendering, job_times (no cluster)."""

from __future__ import annotations

from types import SimpleNamespace

from kuberep.config import TopologySpec
from kuberep.scheduling import get_stack
from kuberep.scheduling.base import JOB_LABEL, RenderContext
from kuberep.scheduling.stack_kueue import QUEUE_LABEL, cluster_queue_spec
from kuberep.workloads.model import Job

GPU_TOPO = TopologySpec.model_validate({"pools": [
    {"name": "gpu-large", "kind": "virtual", "count": 2, "cpu": "96", "memory": "1Ti", "gpus": 8},
    {"name": "gpu-small", "kind": "virtual", "count": 4, "cpu": "16", "memory": "64Gi", "gpus": 2},
    {"name": "cpu", "kind": "virtual", "count": 2, "cpu": "32", "memory": "128Gi"},
    {"name": "w", "kind": "real", "count": 1},
]})


def quotas(spec):
    return {f["name"]: {r["name"]: r["nominalQuota"] for r in f["resources"]}
            for f in spec["resourceGroups"][0]["flavors"]}


def test_quota_from_virtual_capacity_with_flavor_per_pool():
    flavors, spec, covered = cluster_queue_spec(GPU_TOPO, "abc")
    assert covered == ["cpu", "memory", "nvidia.com/gpu"]
    # real pools are not covered; order: cpu-only first, then GPU pools by GPUs per node
    assert [f["pool"] for f in flavors] == ["cpu", "gpu-small", "gpu-large"]
    q = quotas(spec)
    assert q["kuberep-abc-cpu"] == {"cpu": "64", "memory": "256Gi", "nvidia.com/gpu": "0"}
    assert q["kuberep-abc-gpu-small"]["nvidia.com/gpu"] == "8"
    assert q["kuberep-abc-gpu-large"] == {"cpu": "192", "memory": "2048Gi", "nvidia.com/gpu": "16"}
    assert flavors[2]["nodeLabels"] == {"kuberep.dev/pool": "gpu-large"}


def test_reserved_daemonset_requests_are_subtracted():
    topo = TopologySpec.model_validate({"pools": [{"name": "batch", "kind": "virtual", "count": 4, "cpu": "8",
                                                   "memory": "32Gi"}]})
    _, spec, covered = cluster_queue_spec(topo, "x", {"batch": {"cpu": 0.4, "memory": 200 * 1024 ** 2}})
    assert covered == ["cpu", "memory"]
    assert quotas(spec)["kuberep-x-batch"] == {"cpu": "31600m", "memory": "130872Mi"}


def test_build_objects_are_v1beta2_and_owned():
    objs = get_stack("kueue").build_objects(RenderContext(namespace="ns", run_id="r1"), GPU_TOPO)
    assert {o["apiVersion"] for o in objs} == {"kueue.x-k8s.io/v1beta2"}
    assert [o["kind"] for o in objs].count("ResourceFlavor") == 3
    lq = next(o for o in objs if o["kind"] == "LocalQueue")
    cq = next(o for o in objs if o["kind"] == "ClusterQueue")
    assert lq["spec"]["clusterQueue"] == cq["metadata"]["name"]
    assert all(o["metadata"]["labels"]["kuberep.dev/run"] == "r1" for o in objs)


def test_render_suspended_job_with_queue_label():
    job = Job(id="j1", arrival_s=0, replicas=2, min_available=2, gpus=1)
    r = get_stack("kueue").render(job, RenderContext(namespace="ns", run_id="r1", queue="kuberep"))
    (obj,) = r.objects
    assert obj["apiVersion"] == "batch/v1"
    assert obj["metadata"]["labels"][QUEUE_LABEL] == "kuberep"
    assert QUEUE_LABEL not in obj["spec"]["template"]["metadata"]["labels"]  # pod integration must not act
    assert obj["spec"]["suspend"] is True
    assert obj["spec"]["template"]["metadata"]["labels"][JOB_LABEL] == "j1"
    assert obj["spec"]["podFailurePolicy"]["rules"][0]["action"] == "Ignore"
    assert any("not gang" in n for n in r.semantic_notes)


def test_layers_declare_admission():
    st = get_stack("kueue")
    assert st.LAYERS["admission"] and st.LAYERS["pod_scheduler"] == "kube-scheduler"


class FakeKube:
    def __init__(self, workloads, jobs):
        self.custom = SimpleNamespace(list_namespaced_custom_object=lambda *a, **k: {"items": workloads})
        self.batch = SimpleNamespace(list_namespaced_job=lambda *a, **k: SimpleNamespace(items=jobs))


def _job(name, canon):
    return SimpleNamespace(metadata=SimpleNamespace(name=name, labels={JOB_LABEL: canon}))


def _wl(owner, conditions):
    return {"metadata": {"ownerReferences": [{"kind": "Job", "apiVersion": "batch/v1", "name": owner}]},
            "status": {"conditions": conditions}}


def test_job_times_from_workload_conditions_maps_to_canonical_id():
    admitted = _wl("j1-abc", [{"type": "Admitted", "status": "True", "lastTransitionTime": "2026-01-01T00:00:10Z"}])
    pending = _wl("j2-abc", [{"type": "QuotaReserved", "status": "False"}])
    foreign = _wl("other", [{"type": "Admitted", "status": "True", "lastTransitionTime": "2026-01-01T00:00:10Z"}])
    out = get_stack("kueue").job_times(FakeKube([admitted, pending, foreign], [_job("j1-abc", "j1"),
                                                                              _job("j2-abc", "j2")]),
                                       RenderContext(namespace="ns", run_id="r1"))
    assert set(out) == {"j1"}
    assert out["j1"].admitted == 1767225610.0
    assert "1 s resolution" in out["j1"].admission_source


def test_job_times_prefers_client_watch_time():
    st = get_stack("kueue")
    st._watcher = SimpleNamespace(admitted={"j1-abc": 1767225609.5}, stop=lambda: None)
    out = st.job_times(FakeKube([], [_job("j1-abc", "j1")]), RenderContext(namespace="ns", run_id="r1"))
    assert out["j1"].admitted == 1767225609.5
    assert "client watch" in out["j1"].admission_source
