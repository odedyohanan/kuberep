"""Bare pods, limits and synthetic usage profiles (iteration 1, step 7a)."""

from __future__ import annotations

import hashlib
import json

import pytest
import yaml
from pydantic import ValidationError

from kuberep.backends.hybrid import KUBEREP_KWOK, kwok_stage_files, kwok_usage_files
from kuberep.scheduling.base import (
    KWOK_DELAY_ANNOTATION,
    RUN_DURATION_ANNOTATION,
    RenderContext,
)
from kuberep.scheduling.default import DefaultStack
from kuberep.scheduling.stack_volcano import VolcanoStack
from kuberep.workloads.model import BatchWorkload, Job
from kuberep.workloads.usage import UsageProfile, usage_key

VIRTUAL = RenderContext(namespace="ns", run_id="r-abc", target="virtual", run_suffix="abc")
REAL = RenderContext(namespace="ns", run_id="r-abc", target="real", run_suffix="abc")
USAGE = {"cpu": {"profile": "square", "base": 100, "peak": 900, "period_s": 10, "on_s": 3},
         "memory": {"profile": "ramp", "base": 64, "peak": 512.5, "period_s": 60}}


def test_profiles() -> None:
    assert UsageProfile(base=5).value_at(100) == 5
    ramp = UsageProfile(profile="ramp", base=100, peak=300, period_s=10)
    assert [ramp.value_at(t) for t in (0, 5, 10, 99)] == [100, 200, 300, 300]
    sq = UsageProfile(profile="square", base=1, peak=9, period_s=10, on_s=3)
    assert [sq.value_at(t) for t in (0, 2.9, 3, 9.99, 10, 12)] == [9, 9, 1, 1, 9, 9]
    with pytest.raises(ValidationError, match="on_s must be <= period_s"):
        UsageProfile(profile="square", base=1, peak=2, period_s=2, on_s=3)


def test_pod_object_needs_one_replica() -> None:
    with pytest.raises(ValidationError, match="replicas 1"):
        Job(id="a", arrival_s=0, object="pod", replicas=2)


def test_checksum_ignores_unset_new_fields() -> None:
    job = Job(id="a", arrival_s=1, cpu="250m")
    wl = BatchWorkload(name="w", generator="t", jobs=[job])
    legacy = {k: v for k, v in job.model_dump(mode="json").items()
              if k not in ("cpu_limit", "memory_limit", "object", "usage")}
    assert wl.checksum() == hashlib.sha256(json.dumps([legacy], sort_keys=True).encode()).hexdigest()
    pod = BatchWorkload(name="w", generator="t", jobs=[job.model_copy(update={"object": "pod"})])
    assert pod.checksum() != wl.checksum()
    assert json.loads(pod.to_jsonl())["object"] == "pod"


def test_limits_and_usage_on_a_job() -> None:
    job = Job(id="a", arrival_s=0, cpu_limit="1", memory_limit="1Gi", usage=USAGE)
    tpl = DefaultStack().render(job, VIRTUAL).objects[0]["spec"]["template"]
    assert tpl["spec"]["containers"][0]["resources"]["limits"] == {"cpu": "1", "memory": "1Gi"}
    ann = tpl["metadata"]["annotations"]
    assert ann[usage_key("cpu", "profile")] == "square"
    assert ann[usage_key("mem", "peak")] == "512.5"
    assert ann[usage_key("mem", "on-s")] == "0"


def test_bare_pod_virtual() -> None:
    job = Job(id="a", arrival_s=0, object="pod", duration_s=2.5, usage=USAGE)
    r = DefaultStack().render(job, VIRTUAL)
    (pod,) = r.objects
    assert (pod["apiVersion"], pod["kind"], pod["metadata"]["name"]) == ("v1", "Pod", "a-abc")
    assert pod["metadata"]["namespace"] == "ns"
    ann = pod["metadata"]["annotations"]
    assert ann[RUN_DURATION_ANNOTATION] == "2500ms"
    assert KWOK_DELAY_ANNOTATION not in ann
    assert pod["metadata"]["labels"]["kuberep.dev/job"] == "a"
    assert pod["spec"]["restartPolicy"] == "Never"
    assert any("not replaced" in n for n in r.semantic_notes)


def test_bare_pod_real() -> None:
    pod = DefaultStack().render(Job(id="a", arrival_s=0, object="pod", usage=USAGE), REAL).objects[0]
    assert pod["metadata"]["annotations"] == {}
    assert pod["spec"]["containers"][0]["image"].startswith("busybox")


def test_only_the_default_stack_renders_pods() -> None:
    assert DefaultStack.POD_OBJECTS and not VolcanoStack.POD_OBJECTS


def test_kwok_config_matches_the_python_side() -> None:
    assert KUBEREP_KWOK / "pod-complete-bare.yaml" in kwok_stage_files()
    stage = yaml.safe_load((KUBEREP_KWOK / "pod-complete-bare.yaml").read_text())
    assert f'["{RUN_DURATION_ANNOTATION}"]' in stage["spec"]["delay"]["durationFrom"]["expressionFrom"]
    usage, metric = (yaml.safe_load(f.read_text()) for f in kwok_usage_files())
    assert usage["kind"] == "ClusterResourceUsage" and metric["kind"] == "Metric"
    cel = json.dumps(usage)
    for r in ("cpu", "mem"):
        for f in ("profile", "base", "peak", "period-s", "on-s"):
            assert usage_key(r, f) in cel
    assert "pks" not in cel + json.dumps(metric)
    assert {m["name"] for m in metric["spec"]["metrics"]} == {
        "kuberep_pod_cpu_usage_cores", "kuberep_pod_memory_usage_bytes",
        "kuberep_node_cpu_usage_cores", "kuberep_node_memory_usage_bytes"}


def test_run_rejects_trace_with_workload_file(tmp_path, monkeypatch) -> None:
    from typer.testing import CliRunner

    from kuberep.cli import app

    monkeypatch.setenv("KUBEREP_HOME", str(tmp_path / "home"))
    res = CliRunner().invoke(app, ["run", "-s", "homogeneous-batch", "--trace", "t", "--workload-file", "w.json"])
    assert res.exit_code != 0 and "alternatives" in res.output
