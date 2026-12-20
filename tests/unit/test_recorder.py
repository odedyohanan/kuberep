"""``recorder`` collector: dataset rows, provenance and the Parquet files it writes."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pyarrow.parquet as pq
import pytest
import yaml

from kuberep.observe import recorder as rec
from kuberep.observe.collectors import COLLECTORS
from kuberep.observe.pods import PodRecord
from kuberep.results import ArtifactWriter

T0 = 1000.0


def _pod(name: str, node: str | None = "v1", *, created: float = 1.0, bound: float | None = 1.5,
         running: float | None = 2.0, finished: float | None = 5.0, via: str = "watch", **kw: Any) -> PodRecord:
    return PodRecord(
        name=name, job="j1", requests={"cpu": "500m", "memory": "256Mi", "nvidia.com/gpu": "1"},
        seen_created=T0 + created, seen_bound=None if bound is None else T0 + bound,
        seen_running=None if running is None else T0 + running,
        seen_finished=None if finished is None else T0 + finished,
        node=node, phase="Succeeded" if finished else "Pending",
        server_created="2026-12-20T10:00:00Z", server_scheduled="2026-12-20T10:00:01Z", observed_via=via, **kw)


def _node(name: str, *, virtual: bool = True, ready: bool = True) -> Any:
    return SimpleNamespace(
        metadata=SimpleNamespace(name=name, labels={"type": "kwok"} if virtual else {}),
        status=SimpleNamespace(allocatable={"cpu": "4", "memory": "8Gi", "nvidia.com/gpu": "2"},
                               conditions=[SimpleNamespace(type="Ready", status="True" if ready else "False")]))


def test_lifecycle_rows_and_provenance() -> None:
    rows = rec.lifecycle_rows([_pod("p1", "v1"), _pod("p2", "real", finished=None)], T0, "r1", virtual={"v1"})
    p1 = [r for r in rows if r["pod_name"] == "p1"]
    assert [r["event"] for r in p1] == ["created", "scheduled", "running", "finished"]
    assert {r["event"]: r["provenance"] for r in p1} == {
        "created": "observed", "scheduled": "observed", "running": "synthetic", "finished": "synthetic"}
    assert p1[0]["node"] is None and p1[1]["node"] == "v1" and p1[1]["virtual_node"] is True
    assert p1[1]["t"] == 1.5 and p1[0]["t_api"] == pytest.approx(1797760800.0)
    p2 = [r for r in rows if r["pod_name"] == "p2"]
    assert [r["event"] for r in p2] == ["created", "scheduled", "running"]
    assert all(r["provenance"] == "observed" for r in p2)  # real node: the container really ran
    assert all(r["run_id"] == "r1" for r in rows)


def test_decision_rows() -> None:
    rows = rec.decision_rows([_pod("p1"), _pod("p2", None, bound=None, running=None, finished=None,
                                               unschedulable_reason="0/3 nodes are available"),
                              _pod("p3", via="list")], T0, "r1", virtual={"v1"})
    by = {r["pod_name"]: r for r in rows}
    assert by["p1"]["pending_s"] == 0.5 and by["p1"]["node"] == "v1" and by["p1"]["virtual_node"] is True
    assert by["p1"]["cpu_request_m"] == 500 and by["p1"]["mem_request_mi"] == 256 and by["p1"]["gpu_request"] == 1
    assert by["p2"]["node"] is None and by["p2"]["pending_s"] is None
    assert by["p2"]["unschedulable_reason"] == "0/3 nodes are available"
    assert by["p3"]["pending_s"] is None  # first seen in a relist: no precise latency


def test_node_rows_count_only_active_pods() -> None:
    pods = [_pod("a", "v1", finished=None), _pod("b", "v1", finished=None), _pod("done", "v1"),
            _pod("pending", None, bound=None, running=None, finished=None)]
    rows = rec.node_rows([_node("v1"), _node("real", virtual=False, ready=False)], pods, 3.25, "r1")
    by = {r["node"]: r for r in rows}
    assert by["v1"]["cpu_requested_m"] == 1000 and by["v1"]["mem_requested_mi"] == 512 and by["v1"]["pod_count"] == 2
    assert by["v1"]["cpu_alloc_m"] == 4000 and by["v1"]["mem_alloc_mi"] == 8192 and by["v1"]["gpu_alloc"] == 2
    assert by["v1"]["virtual_node"] is True and by["real"]["virtual_node"] is False
    assert by["real"]["ready"] is False and by["real"]["pod_count"] == 0
    assert by["v1"]["t"] == 3.25


def test_registered() -> None:
    assert COLLECTORS["recorder"] is rec.RecorderCollector


class FakeObserver:
    def __init__(self, records: list[PodRecord]) -> None:
        self.records = records
        self.stopped = False

    def snapshot(self) -> list[PodRecord]:
        return list(self.records)

    def stop(self) -> None:
        self.stopped = True


def test_stop_writes_parquet_and_schema(tmp_path: Path) -> None:
    c = rec.RecorderCollector()
    c.t0 = T0
    c.observer = FakeObserver([_pod("p1", "v1"), _pod("p2", "v1", finished=None)])
    ctx = SimpleNamespace(kube=SimpleNamespace(nodes=lambda: [_node("v1")]), run_id="r1",
                          artifacts=ArtifactWriter(tmp_path, "r1"))
    c._sample(ctx)  # type: ignore[arg-type]
    metrics = {m.name: m.value for m in c.stop(ctx)}  # type: ignore[arg-type]
    assert c.observer.stopped
    assert metrics == {"dataset_pods": 2, "dataset_node_samples": 2}
    d = tmp_path / "r1" / "dataset"
    lifecycle = pq.read_table(d / "pod_lifecycle.parquet")
    assert lifecycle.column_names == list(rec.LIFECYCLE_COLUMNS)
    assert lifecycle.num_rows == 7
    assert set(lifecycle.column("provenance").to_pylist()) == {"observed", "synthetic"}
    decisions = pq.read_table(d / "scheduling_decisions.parquet").to_pylist()
    assert [r["pod_name"] for r in decisions] == ["p1", "p2"]
    nodes = pq.read_table(d / "node_state.parquet")
    assert nodes.column_names == list(rec.NODE_COLUMNS) and nodes.num_rows == 2
    meta = yaml.safe_load((d / "dataset.yaml").read_text())
    assert meta["run_id"] == "r1" and meta["schema_version"] == rec.SCHEMA_VERSION
    assert meta["tables"]["pod_lifecycle.parquet"]["rows"] == 7
    assert "synthetic" in meta["provenance"]
    assert "dataset/pod_lifecycle.parquet" in ctx.artifacts.files


def test_empty_run_writes_empty_tables(tmp_path: Path) -> None:
    c = rec.RecorderCollector()
    c.t0 = T0
    c.observer = FakeObserver([])
    ctx = SimpleNamespace(kube=SimpleNamespace(nodes=lambda: []), run_id="r0", artifacts=ArtifactWriter(tmp_path, "r0"))
    c.stop(ctx)  # type: ignore[arg-type]
    t = pq.read_table(tmp_path / "r0" / "dataset" / "scheduling_decisions.parquet")
    assert t.num_rows == 0 and t.column_names == list(rec.DECISION_COLUMNS)


def test_node_sample_errors_are_counted(tmp_path: Path) -> None:
    def boom() -> list[Any]:
        raise ConnectionError("api down")

    c = rec.RecorderCollector()
    c.t0 = T0
    c.observer = FakeObserver([])
    c._sample(SimpleNamespace(kube=SimpleNamespace(nodes=boom), run_id="r"))  # type: ignore[arg-type]
    assert c.errors == 1 and c.samples == []


def test_missing_pyarrow_fails_before_the_run(monkeypatch: pytest.MonkeyPatch) -> None:
    import builtins

    real_import = builtins.__import__

    def no_pyarrow(name: str, *args: Any, **kwargs: Any) -> Any:
        if name.startswith("pyarrow"):
            raise ImportError(name)
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", no_pyarrow)
    from kuberep.errors import ConfigError

    with pytest.raises(ConfigError, match="pyarrow"):
        rec.RecorderCollector().start(SimpleNamespace())  # type: ignore[arg-type]


def test_bad_interval(monkeypatch: pytest.MonkeyPatch) -> None:
    from kuberep.errors import ConfigError

    monkeypatch.setenv("KUBEREP_RECORDER_INTERVAL", "0")
    with pytest.raises(ConfigError, match="INTERVAL"):
        rec.RecorderCollector().start(SimpleNamespace())  # type: ignore[arg-type]
