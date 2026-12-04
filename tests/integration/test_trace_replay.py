"""Acceptance G - workload replay on a real (KWOK) environment.

Load a bundled real-data trace excerpt, validate its schema, replay its arrival sequence twice with the
same seed and configuration, and verify the recorded inputs are identical.

Run: pytest -m integration tests/integration/test_trace_replay.py
Env: KUBEREP_TEST_ENV (default "trace-it-e") names the environment; it is always destroyed.
"""

from __future__ import annotations

import json
import os

import pytest

pytestmark = pytest.mark.integration

PARAMS = {"max_jobs": 12, "compression": 40, "max_duration_s": 8, "stall_s": 20}


def _read(result, name):
    return (result.directory / name).read_text()


def test_trace_replay_is_input_reproducible(tmp_path):
    from kuberep.lab import Lab

    lab = Lab("scheduler-large-scale", name=os.environ.get("KUBEREP_TEST_ENV", "trace-it-e"),
              topology={"parameters": {"fleet.count": 10}}, results_dir=tmp_path / "results")
    try:
        lab.up()
        runs = [lab.run("trace-replay", seed=11, workload_source="trace", trace="google-2011-sample",
                        parameters=PARAMS, reset_before_run=True, name=f"replay-{i}") for i in (1, 2)]
    finally:
        lab.down()

    a, b = runs
    for r in runs:
        assert r.status == "succeeded", (r.status, r.error)
        assert r.inputs["workload_source"] == "trace" and r.inputs["trace"] == "google-2011-sample"
        meta = json.loads(_read(r, "workload-meta.json"))
        assert meta["kind"] == "trace-derived"
        assert meta["provenance"]["raw"]["sha256_verified"] is True
        assert meta["provenance"]["license"] == "CC-BY-4.0"
        assert r.value("jobs_pending_at_end") in (0, None)
    assert a.inputs["workload_checksum"] == b.inputs["workload_checksum"]
    assert a.inputs["seed"] == b.inputs["seed"] == 11
    assert a.inputs["parameters"] == b.inputs["parameters"]
    assert a.inputs["workload_provenance"] == b.inputs["workload_provenance"]
    assert _read(a, "workload.jsonl") == _read(b, "workload.jsonl")
    assert len(_read(a, "workload.jsonl").splitlines()) == PARAMS["max_jobs"]
