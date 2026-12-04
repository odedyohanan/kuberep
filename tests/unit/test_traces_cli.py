"""`kuberep traces` CLI and Lab trace wiring (no cluster, no network)."""

from __future__ import annotations

import json

import pytest
from typer.testing import CliRunner

from kuberep.cli import app
from kuberep.errors import ConfigError
from kuberep.workloads.model import BatchWorkload

runner = CliRunner()


@pytest.fixture(autouse=True)
def _isolated_home(tmp_path, monkeypatch):
    monkeypatch.setenv("KUBEREP_HOME", str(tmp_path / "home"))
    monkeypatch.delenv("KUBEREP_CATALOG_PATH", raising=False)


def test_traces_list_json():
    res = runner.invoke(app, ["traces", "list", "--json"])
    assert res.exit_code == 0, res.output
    rows = {r["name"]: r for r in json.loads(res.output)}
    assert rows["synthetic-small"]["origin"] == "bundled" and rows["synthetic-small"]["available"]
    assert rows["alibaba-gpu-v2020"]["origin"] == "remote" and not rows["alibaba-gpu-v2020"]["available"]


def test_traces_inspect_shows_license_and_schema():
    res = runner.invoke(app, ["traces", "inspect", "alibaba-gpu-v2020-sample", "--json"])
    assert res.exit_code == 0, res.output
    d = json.loads(res.output)
    assert d["license"] == "CC-BY-4.0" and d["citation"] and d["available_locally"]
    assert [c["name"] for c in d["schema"]][:2] == ["job_name", "task_name"]
    assert d["excerpt"] and d["size_bytes"] == 28897


def test_traces_normalize_writes_canonical_workload(tmp_path):
    out = tmp_path / "wl.json"
    res = runner.invoke(app, ["traces", "normalize", "google-2011-sample", "--seed", "3", "-p", "max_jobs=12",
                              "--out", str(out), "--json"])
    assert res.exit_code == 0, res.output
    summary = json.loads(res.output)
    wl = BatchWorkload.model_validate(json.loads(out.read_text()))
    assert summary["workload_checksum"] == wl.checksum() and len(wl.jobs) == 12
    res2 = runner.invoke(app, ["traces", "normalize", "google-2011-sample", "--seed", "3", "-p", "max_jobs=12",
                               "--json"])
    assert json.loads(res2.output)["workload_checksum"] == wl.checksum()


def test_traces_normalize_jsonl():
    res = runner.invoke(app, ["traces", "normalize", "synthetic-small", "--jsonl", "-p", "max_jobs=3"])
    assert res.exit_code == 0
    assert len(res.output.strip().splitlines()) == 3


def test_lab_resolves_trace_without_cluster():
    from kuberep.lab import Lab

    lab = Lab("scheduler-large-scale", name="unit-e")
    sc = lab.catalog.scenario("trace-replay")
    params = sc.resolve_parameters(None)
    assert lab._resolve_trace(sc, params, "synthetic", None) == ("trace", "synthetic-small")
    params = sc.resolve_parameters(None)
    assert lab._resolve_trace(sc, params, "trace", "google-2011-sample") == ("trace", "google-2011-sample")
    assert params["trace"] == "google-2011-sample"
    with pytest.raises(ConfigError, match="not in the local cache"):
        lab._resolve_trace(sc, sc.resolve_parameters(None), "trace", "alibaba-gpu-v2020")
    with pytest.raises(ConfigError, match="unknown trace"):
        lab._resolve_trace(sc, sc.resolve_parameters(None), "trace", "nope")
    batch = lab.catalog.scenario("batch-burst")
    assert lab._resolve_trace(batch, batch.resolve_parameters(None), "synthetic", None) == ("synthetic", None)


def test_validate_experiment_with_trace(tmp_path):
    exp = tmp_path / "exp.yaml"
    exp.write_text("""
apiVersion: kuberep.dev/v1alpha1
kind: Experiment
metadata: {name: replay}
environment: {profile: scheduler-large-scale, name: val-e}
workload:
  source: trace
  trace: google-2011-sample
  scenario: trace-replay
  seed: 7
  parameters: {max_jobs: 10}
""")
    res = runner.invoke(app, ["validate", str(exp), "--json"])
    assert res.exit_code == 0, res.output
    bad = exp.read_text().replace("google-2011-sample", "alibaba-gpu-v2020")
    exp.write_text(bad)
    res = runner.invoke(app, ["validate", str(exp), "--json"])
    assert res.exit_code != 0
