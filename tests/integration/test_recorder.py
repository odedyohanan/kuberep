"""Real-cluster test for the `recorder` collector on a small KWOK environment (about 30 s).

Run: pytest -m integration tests/integration/test_recorder.py
Needs docker, kwokctl and pyarrow. KUBEREP_IT_ENV changes the environment name (default 'it-recorder').
"""

from __future__ import annotations

import os

import pytest

from kuberep.lab import Lab

pq = pytest.importorskip("pyarrow.parquet")
pytestmark = pytest.mark.integration

ENV = os.environ.get("KUBEREP_IT_ENV", "it-recorder")


def test_recorder_dataset_matches_the_run(tmp_path, monkeypatch):
    monkeypatch.setenv("KUBEREP_RECORDER_INTERVAL", "1")
    lab = Lab("scheduler-large-scale", name=ENV, results_dir=tmp_path, topology={"parameters": {"fleet.count": 3}})
    with lab:
        r = lab.run("homogeneous-batch", seed=5, smoke=True, collectors=["kubernetes-events", "recorder"])
        assert r.ok, r.error
        d = r.directory / "dataset"
        decisions = pq.read_table(d / "scheduling_decisions.parquet").to_pylist()
        assert len(decisions) == r.metric("dataset_pods").value > 0
        assert all(x["run_id"] == r.id for x in decisions)
        assert all(x["node"] and x["virtual_node"] for x in decisions)  # every pod placed on a KWOK node
        assert all(x["pending_s"] is None or x["pending_s"] >= 0 for x in decisions)

        lifecycle = pq.read_table(d / "pod_lifecycle.parquet").to_pylist()
        finished = [x for x in lifecycle if x["event"] == "finished"]
        assert finished and all(x["provenance"] == "synthetic" for x in finished)
        assert all(x["provenance"] == "observed" for x in lifecycle if x["event"] in ("created", "scheduled"))

        nodes = pq.read_table(d / "node_state.parquet").to_pylist()
        assert {x["node"] for x in nodes} >= {x["node"] for x in decisions}
        assert len({x["t"] for x in nodes}) >= 2  # sampled more than once
        assert (d / "dataset.yaml").exists()
