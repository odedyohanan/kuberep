"""Volcano adapter: rendering and semantic notes (no cluster)."""

from __future__ import annotations

from kuberep.scheduling import get_stack
from kuberep.scheduling.base import JOB_LABEL, RenderContext
from kuberep.scheduling.stack_volcano import queue_name
from kuberep.workloads.model import Job


def ctx(**kw):
    return RenderContext(namespace="kuberep-workloads", run_id="run-1", queue=queue_name("run-1"), **kw)


def test_registered_with_layers_and_semantics():
    st = get_stack("volcano")
    assert st.COMPONENTS == ["volcano"]
    assert st.LAYERS["pod_scheduler"].startswith("volcano-scheduler")
    assert st.LAYERS["admission"] is None
    assert any("Gang" in s for s in st.SEMANTICS)


def test_render_gang_job():
    job = Job(id="j1", arrival_s=0, replicas=4, min_available=4, cpu="2", memory="4Gi", duration_s=5)
    r = get_stack("volcano").render(job, ctx())
    (obj,) = r.objects
    assert obj["apiVersion"] == "batch.volcano.sh/v1alpha1" and obj["kind"] == "Job"
    spec = obj["spec"]
    assert spec["schedulerName"] == "volcano"
    assert spec["minAvailable"] == 4
    assert spec["queue"] == queue_name("run-1")
    task = spec["tasks"][0]
    assert task["replicas"] == 4
    assert task["template"]["spec"]["schedulerName"] == "volcano"
    assert task["template"]["metadata"]["labels"][JOB_LABEL] == "j1"
    assert r.semantic_notes == []


def test_no_gang_requirement_is_not_silently_added():
    job = Job(id="j2", arrival_s=0, replicas=3)
    spec = get_stack("volcano").render(job, ctx()).objects[0]["spec"]
    assert spec["minAvailable"] == 1  # Volcano's webhook would default it to replicas (gang) otherwise


def test_unsupported_fields_reported():
    job = Job(id="j3", arrival_s=0, replicas=2, min_available=5, queue="team-a")
    r = get_stack("volcano").render(job, ctx())
    assert r.objects[0]["spec"]["minAvailable"] == 2
    assert any("clamped" in n for n in r.semantic_notes)
    assert any("team-a" in n for n in r.semantic_notes)


def test_priority_class_propagates():
    job = Job(id="j4", arrival_s=0, priority=100)
    r = get_stack("volcano").render(job, ctx(priority_classes={100: "kuberep-priority-100"}))
    assert r.objects[0]["spec"]["priorityClassName"] == "kuberep-priority-100"


def test_queue_name_is_stable_and_short():
    assert queue_name("a") == queue_name("a") != queue_name("b")
    assert len(queue_name("x" * 200)) <= 63
