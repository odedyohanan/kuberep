"""KAI adapter rendering (no cluster)."""

from __future__ import annotations

from kuberep.catalog import Catalog
from kuberep.scheduling import get_stack
from kuberep.scheduling.base import JOB_LABEL, RenderContext
from kuberep.workloads.model import Job


def test_render_kai_job():
    job = Job(id="g1", arrival_s=0, replicas=2, min_available=2, gpus=4, queue="team")
    r = get_stack("kai").render(job, RenderContext(namespace="ns", run_id="r"))
    (obj,) = r.objects
    tpl = obj["spec"]["template"]
    assert obj["apiVersion"] == "batch/v1"
    assert tpl["spec"]["schedulerName"] == "kai-scheduler"
    assert tpl["metadata"]["labels"]["kai.scheduler/queue"] == "default-queue"
    assert tpl["metadata"]["labels"][JOB_LABEL] == "g1"
    res = tpl["spec"]["containers"][0]["resources"]
    assert res["requests"]["nvidia.com/gpu"] == "4" == res["limits"]["nvidia.com/gpu"]
    assert len(r.semantic_notes) == 2  # min_available and queue are reported, not dropped


def test_kai_component_and_profile():
    cat = Catalog.load()
    comp = cat.component("kai-scheduler")
    assert comp.spec.install.chart.startswith("oci://") and comp.spec.functional_check == "kai-gpu-job"
    assert "mutating:mutating-kai-admission" in comp.spec.uninstall.webhook_configurations
    assert "kai" in cat.profile("gpu-scheduling").spec.supported_stacks
    assert get_stack("kai").COMPONENTS == ["kai-scheduler"]
