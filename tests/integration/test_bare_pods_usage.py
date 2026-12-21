"""Real-cluster test for bare pods, limits and synthetic usage on a small KWOK and a hybrid environment (about 2 min each).

Run: pytest -m integration tests/integration/test_bare_pods_usage.py
Needs docker (with compose), kwokctl and the pinned Prometheus and Grafana images.
KUBEREP_IT_ENV changes the environment name (default 'it-usage').
"""

from __future__ import annotations

import json
import os
import time

import pyarrow.parquet as pq
import pytest
import yaml

from kuberep.components.external import http_get
from kuberep.lab import Lab
from kuberep.workloads.model import BatchWorkload, Job

pytestmark = pytest.mark.integration

ENV = os.environ.get("KUBEREP_IT_ENV", "it-usage")
DURATION_S = 20


def _workload() -> BatchWorkload:
    cpu = {"profile": "constant", "base": 250}
    mem = {"profile": "ramp", "base": 64, "peak": 128, "period_s": 10}
    jobs = [Job(id=f"p{i}", arrival_s=i, object="pod", cpu="500m", memory="256Mi", cpu_limit="1",
                memory_limit="512Mi", duration_s=DURATION_S, usage={"cpu": cpu, "memory": mem}, source={"k": "v"})
            for i in range(3)]
    jobs.append(Job(id="j0", arrival_s=0, duration_s=5, usage={"cpu": cpu}, source={"k": "v"}))  # a Job next to bare pods
    return BatchWorkload(name="usage", generator="test", jobs=jobs)


def _query(prom: str, q: str) -> list[dict]:
    status, body = http_get(f"{prom}/api/v1/query?query={q}")
    assert status == 200, body
    return json.loads(body)["data"]["result"]


@pytest.mark.parametrize("parent, topology", [
    ("scheduler-large-scale", {"parameters": {"fleet.count": 2}}),  # kwok: kwok-controller container
    ("batch-scheduling", None),  # hybrid: kwok-controller pod, scraped through the kind node's NodePort
], ids=["kwok", "hybrid"])
def test_bare_pods_complete_and_report_usage(tmp_path, monkeypatch, parent, topology):
    proj = tmp_path / ".kuberep"
    (proj / "profiles").mkdir(parents=True)
    (proj / "profiles" / "usage-lab.yaml").write_text(yaml.safe_dump({
        "apiVersion": "kuberep.dev/v1alpha1", "kind": "Profile", "metadata": {"name": "usage-lab"},
        "spec": {"extends": parent, "workload_sources": ["synthetic", "trace", "file"],
                 "add_collectors": ["recorder"]}}))
    monkeypatch.setenv("KUBEREP_PROJECT_DIR", str(proj))
    wfile = tmp_path / "workload.json"
    wfile.write_text(_workload().model_dump_json())

    lab = Lab("usage-lab", name=f"{ENV}-{parent[:5]}", results_dir=tmp_path / "results", topology=topology)
    with lab:
        lab.install_component("observability")
        prom = lab.status()["endpoints"]["observability"]["prometheus"]
        r = lab.run("homogeneous-batch", seed=1, workload_source="file", workload_file=str(wfile))
        assert r.ok, r.error

        pods = [json.loads(x) for x in (r.directory / "pods.jsonl").read_text().splitlines()]
        bare = [p for p in pods if p["name"].startswith("p")]
        assert len(bare) == 3 and all(p["phase"] == "Succeeded" for p in bare)
        for p in bare:  # running time == declared duration (KubeREP stage, no jitter)
            ran = p["seen_finished"] - p["seen_running"]
            assert DURATION_S - 2 < ran < DURATION_S + 4, p

        # Usage gauges from the KWOK Metric, scraped through KWOK's service discovery.
        q = "max_over_time(kuberep_pod_cpu_usage_cores[10m])"
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline and len(_query(prom, q)) < 3:
            time.sleep(3)
        cpu = {x["metric"]["pod"]: float(x["value"][1]) for x in _query(prom, q)}
        assert {n for n in cpu if n.startswith("p")} == {p["name"] for p in bare}, cpu
        assert all(abs(v - 0.25) < 1e-6 for n, v in cpu.items() if n.startswith("p")), cpu
        mem = _query(prom, "max_over_time(kuberep_pod_memory_usage_bytes[10m])")
        peak = max(float(x["value"][1]) for x in mem)
        assert 64 * 2**20 < peak <= 128 * 2**20, mem

        # The recorder's dataset: the submitted workload and the model's true usage.
        d = r.directory / "dataset"
        jobs = pq.read_table(d / "jobs.parquet").to_pylist()
        assert {j["job"] for j in jobs} == {"p0", "p1", "p2", "j0"}
        assert {j["cpu_profile"] for j in jobs} == {"constant"} and {j["source_k"] for j in jobs} == {"v"}
        usage = pq.read_table(d / "pod_usage.parquet").to_pylist()
        bare_usage = [u for u in usage if u["job"].startswith("p")]
        assert {u["pod_name"] for u in bare_usage} == {p["name"] for p in bare}
        assert all(u["cpu_usage_m"] == 250 and 64 <= u["mem_usage_mi"] <= 128 for u in bare_usage), bare_usage
        nodes = pq.read_table(d / "node_state.parquet").to_pylist()
        assert max(n["cpu_usage_m"] or 0 for n in nodes) >= 250
