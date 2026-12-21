"""Recorder: the submitted workload (jobs.parquet) and synthetic usage ground truth (pod_usage.parquet)."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pyarrow.parquet as pq
import pytest
import yaml

from kuberep.observe import recorder as rec
from kuberep.observe.pods import PodRecord
from kuberep.results import ArtifactWriter
from kuberep.workloads.model import BatchWorkload, Job

T0 = 1_797_760_800.0  # 2026-12-20T10:00:00Z, so server and client times share an origin here


def _iso(epoch: float) -> str:
    return datetime.fromtimestamp(epoch, tz=UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _pod(name: str, job: str, node: str = "v1", *, created: float = 0.0, running: float = 1.0,
         finished: float | None = None) -> PodRecord:
    return PodRecord(name=name, job=job, requests={"cpu": "500m", "memory": "256Mi"}, node=node,
                     seen_created=T0 + created, seen_bound=T0 + created + 0.2, seen_running=T0 + running,
                     seen_finished=None if finished is None else T0 + finished, server_created=_iso(T0 + created))


def _jobs() -> list[Job]:
    ramp = {"profile": "ramp", "base": 100, "peak": 300, "period_s": 10}
    return [
        Job(id="a", arrival_s=0, object="pod", cpu="500m", memory="256Mi", cpu_limit="1", memory_limit="1Gi",
            usage={"cpu": ramp, "memory": {"profile": "constant", "base": 64}},
            source={"regime": "burst", "row": 3}),
        Job(id="b", arrival_s=1, usage={"cpu": {"profile": "constant", "base": 50}}, source={"regime": "calm"}),
        Job(id="c", arrival_s=2),  # no usage profile
    ]


def _samples(times: list[float], nodes: dict[str, bool]) -> list[dict[str, Any]]:
    return [{"run_id": "r", "t": t, "node": n, "virtual_node": v} for t in times for n, v in nodes.items()]


def test_job_rows_cover_the_submitted_workload() -> None:
    rows, cols = rec.job_rows(_jobs(), "r")
    a = rows[0]
    assert (a["cpu_request_m"], a["mem_request_mi"], a["cpu_limit_m"], a["mem_limit_mi"]) == (500, 256, 1000, 1024)
    assert (a["cpu_profile"], a["cpu_base"], a["cpu_peak"], a["cpu_period_s"]) == ("ramp", 100, 300, 10)
    assert (a["mem_profile"], a["mem_base"]) == ("constant", 64)
    assert rows[2]["cpu_profile"] is None and rows[2]["cpu_limit_m"] is None
    assert [r.get("source_regime") for r in rows] == ["burst", "calm", None]
    assert cols["source_regime"] == "workload source.regime" and "source_row" in cols
    assert list(cols)[: len(rec.JOB_COLUMNS)] == list(rec.JOB_COLUMNS)


def test_mixed_source_values_become_json_text() -> None:
    jobs = [Job(id="x", arrival_s=0, source={"k": 1}), Job(id="y", arrival_s=0, source={"k": "one"}),
            Job(id="z", arrival_s=0, source={"k": {"nested": True}})]
    rows, _ = rec.job_rows(jobs, "r")
    assert [r["source_k"] for r in rows] == ["1", "one", '{"nested": true}']


def test_usage_follows_the_model_at_pod_age() -> None:
    jobs = {j.id: j for j in _jobs()}
    pods = [_pod("a-0", "a", created=0.0, running=1.0, finished=12.0),
            _pod("b-0", "b", created=2.0, running=3.0),
            _pod("c-0", "c"),  # no profile: no rows
            _pod("a-real", "a", node="real-1")]  # real node: KWOK does not model it
    samples = _samples([0.5, 5.0, 10.0, 15.0], {"v1": True, "real-1": False})
    rows = rec.usage_rows(samples, pods, jobs, T0, "r")
    a = [(r["t"], r["age_s"], r["cpu_usage_m"], r["mem_usage_mi"]) for r in rows if r["pod_name"] == "a-0"]
    # not yet running at 0.5; finished at 12 -> no row at 15; ramp 100->300 over 10 s
    assert a == [(5.0, 5.0, 200.0, 64.0), (10.0, 10.0, 300.0, 64.0)]
    b = [(r["t"], r["cpu_usage_m"], r["mem_usage_mi"]) for r in rows if r["pod_name"] == "b-0"]
    assert b == [(5.0, 50.0, None), (10.0, 50.0, None), (15.0, 50.0, None)]
    assert {r["pod_name"] for r in rows} == {"a-0", "b-0"}

    rec.add_node_usage(samples, rows)
    v1 = {s["t"]: (s["cpu_usage_m"], s["mem_usage_mi"]) for s in samples if s["node"] == "v1"}
    assert v1 == {0.5: (0.0, 0.0), 5.0: (250.0, 64.0), 10.0: (350.0, 64.0), 15.0: (50.0, 0.0)}
    assert all(s["cpu_usage_m"] is None for s in samples if s["node"] == "real-1")


class FakeObserver:
    def __init__(self, records: list[PodRecord]) -> None:
        self.records = records

    def snapshot(self) -> list[PodRecord]:
        return list(self.records)

    def stop(self) -> None:
        pass


def _node(name: str) -> Any:
    return SimpleNamespace(metadata=SimpleNamespace(name=name, labels={"type": "kwok"}),
                           status=SimpleNamespace(allocatable={"cpu": "4", "memory": "8Gi"},
                                                  conditions=[SimpleNamespace(type="Ready", status="True")]))


@pytest.mark.parametrize("with_workload", [True, False])
def test_stop_writes_jobs_and_usage(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, with_workload: bool) -> None:
    c = rec.RecorderCollector()
    c.t0 = T0
    c.observer = FakeObserver([_pod("a-0", "a", created=0.0, running=1.0)])
    ctx = SimpleNamespace(kube=SimpleNamespace(nodes=lambda: [_node("v1")]), run_id="r",
                          artifacts=ArtifactWriter(tmp_path, "r"))
    if with_workload:
        ctx.artifacts.text("workload.jsonl", BatchWorkload(name="w", generator="t", jobs=_jobs()).to_jsonl())
    monkeypatch.setattr(rec, "now", lambda: T0 + 5.0)
    c.stop(ctx)  # type: ignore[arg-type]
    d = tmp_path / "r" / "dataset"
    jobs = pq.read_table(d / "jobs.parquet")
    usage = pq.read_table(d / "pod_usage.parquet").to_pylist()
    nodes = pq.read_table(d / "node_state.parquet").to_pylist()
    meta = yaml.safe_load((d / "dataset.yaml").read_text())
    if with_workload:
        assert jobs.num_rows == 3 and "source_regime" in jobs.column_names
        assert [(u["pod_name"], u["cpu_usage_m"]) for u in usage] == [("a-0", 200.0)]
        assert nodes[0]["cpu_usage_m"] == 200.0
        assert meta["tables"]["jobs.parquet"]["columns"]["source_regime"] == "workload source.regime"
    else:
        assert jobs.num_rows == 0 and usage == [] and nodes[0]["cpu_usage_m"] == 0.0
    assert meta["schema_version"] == 2
