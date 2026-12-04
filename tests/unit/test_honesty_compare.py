"""``compare.Comparison``: inputs comparability, per-run columns, caveats and censored counts (no cluster)."""

from __future__ import annotations

import json

from kuberep.compare import KEY_METRICS, METRIC_CAVEATS, Comparison
from kuberep.observe.metrics import Metric, distribution
from kuberep.observe.scheduling import _censored_dist
from kuberep.results import ExperimentResult


def result(stack: str | None, run_id: str, *, status: str = "succeeded", checksum: str = "c" * 64, fp: str = "fp1",
           seed: int = 42, metrics: list[Metric] | None = None, name: str = "batch-burst") -> ExperimentResult:
    r = ExperimentResult(id=run_id, name=name, scenario="batch-burst", profile="p", stack=stack, status=status,
                         started=0.0, ended=1.0, metrics=metrics or [])
    r.inputs = {"workload_checksum": checksum, "inputs_fingerprint": fp, "seed": seed}
    return r


def qw(values, lower_bounds=()) -> Metric:
    return Metric(name="queue_wait_s", value=_censored_dist(list(values), list(lower_bounds)), unit="s",
                  provenance="measured")


def test_identical_inputs_are_comparable():
    c = Comparison([result("default", "r-aaaaaa"), result("kueue", "r-bbbbbb")])
    assert c.comparable_inputs() == (True, [])
    assert c.to_dict()["inputs_comparable"] is True


def test_differing_checksums_are_flagged():
    ok, problems = Comparison([result("default", "r1", checksum="a" * 64),
                               result("kueue", "r2", checksum="b" * 64)]).comparable_inputs()
    assert not ok
    assert len(problems) == 1 and problems[0].startswith("workload checksums differ")


def test_missing_checksum_is_flagged():
    r2 = result("kueue", "r2")
    del r2.inputs["workload_checksum"]
    ok, problems = Comparison([result("default", "r1"), r2]).comparable_inputs()
    assert not ok and any("checksums differ" in p for p in problems)


def test_differing_fingerprints_are_flagged():
    ok, problems = Comparison([result("default", "r1", fp="x"), result("kueue", "r2", fp="y")]).comparable_inputs()
    assert not ok
    assert problems == ["effective configurations differ beyond the scheduling stack (inputs_fingerprint)"]


def test_differing_seeds_are_flagged():
    ok, problems = Comparison([result("default", "r1", seed=1), result("kueue", "r2", seed=2)]).comparable_inputs()
    assert not ok
    assert len(problems) == 1 and problems[0].startswith("seeds differ")


def test_non_succeeded_runs_make_inputs_not_comparable():
    c = Comparison([result("default", "r1"), result("volcano", "r2", status="incomplete"),
                    result("kueue", "r3", status="timeout")])
    ok, problems = c.comparable_inputs()
    assert not ok
    assert problems == ["non-successful runs (numbers are partial): volcano=incomplete, kueue=timeout"]


def test_all_problems_reported_together():
    c = Comparison([result("default", "r1", checksum="a", fp="x", seed=1),
                    result("kueue", "r2", checksum="b", fp="y", seed=2, status="failed")])
    _, problems = c.comparable_inputs()
    assert len(problems) == 4


def test_duplicate_stacks_get_disambiguated_columns():
    a = result("default", "20260101-000000-batch-aaaaaa", metrics=[Metric(name="jobs_completed", value=3,
                                                                          provenance="simulated")])
    b = result("default", "20260101-000001-batch-bbbbbb", status="incomplete",
               metrics=[Metric(name="jobs_completed", value=1, provenance="simulated")])
    k = result("kueue", "20260101-000002-batch-cccccc", metrics=[Metric(name="jobs_completed", value=2,
                                                                        provenance="simulated")])
    c = Comparison([a, b, k])
    cols = [c._col(r) for r in c.results]
    assert cols == ["default#aaaaaa", "default#bbbbbb (incomplete)", "kueue"]
    assert len(set(cols)) == 3
    row = next(r for r in c.table() if r["metric"] == "jobs_completed")
    assert (row["default#aaaaaa"], row["default#bbbbbb (incomplete)"], row["kueue"]) == (3, 1, 2)
    assert row["provenance"] == "simulated"


def test_runs_without_stack_use_name_as_column():
    c = Comparison([result(None, "r-aaaaaa", name="exp-a"), result(None, "r-bbbbbb", name="exp-b")])
    assert [c._col(r) for r in c.results] == ["exp-a", "exp-b"]
    assert c.semantics() == {"exp-a": [], "exp-b": []}


def test_table_covers_key_metrics_with_caveats_and_missing_as_none():
    c = Comparison([result("default", "r1", metrics=[qw([1.0, 2.0])])])
    rows = {r["metric"]: r for r in c.table()}
    assert list(rows) == KEY_METRICS
    for name, caveat in METRIC_CAVEATS.items():
        if name in rows:
            assert rows[name]["caveat"] == caveat
    assert rows["makespan_s"]["default"] is None  # not emitted -> None, not 0
    assert rows["queue_wait_s"]["default"] == {"p50": 1.0, "p95": 2.0, "max": 2.0, "n": 2}  # no censoring key


def test_mixed_provenance_is_shown():
    c = Comparison([result("default", "r1", metrics=[Metric(name="makespan_s", value=10.0, provenance="simulated")]),
                    result("kueue", "r2", metrics=[Metric(name="makespan_s", value=None, provenance="unavailable",
                                                          reason="not all jobs completed")])])
    row = next(r for r in c.table() if r["metric"] == "makespan_s")
    assert row["provenance"] == "simulated,unavailable"
    assert row["kueue"] is None


def test_censored_counts_in_table_and_markdown(tmp_path):
    censored = result("volcano", "r-vvvvvv", status="incomplete", metrics=[qw([1.0, None, None], [30.0, 30.0])])
    full = result("default", "r-dddddd", metrics=[qw([5.0, 6.0, 7.0])])
    c = Comparison([full, censored])
    row = next(r for r in c.table() if r["metric"] == "queue_wait_s")
    assert row["volcano (incomplete)"]["censored"] == 2
    assert row["volcano (incomplete)"]["n"] == 1
    assert "censored" not in row["default"]
    out = c.export(tmp_path)
    md = (out / "comparison.md").read_text()
    qline = next(line for line in md.splitlines() if line.startswith("| queue_wait_s |"))
    assert "(n=1, censored 2)" in qline
    assert "(n=3)" in qline
    assert "WARNING: non-successful runs (numbers are partial): volcano=incomplete" in md
    assert "identical workload inputs: **False**" in md
    js = json.loads((out / "comparison.json").read_text())
    assert js["inputs_comparable"] is False
    assert [r["status"] for r in js["runs"]] == ["succeeded", "incomplete"]


def test_report_lists_caveats_semantics_and_no_ranking():
    c = Comparison([result("default", "r1", metrics=[Metric(name="queue_wait_s", value=distribution([1.0]),
                                                            provenance="measured")]),
                    result("kueue", "r2")])
    md = c.report()
    assert "## Metric caveats" in md
    for name in ("queue_wait_s", "admission_wait_s", "pod_scheduling_latency_s", "partial_placements_at_end",
                 "gpu_fragmentation_at_peak"):
        assert f"- `{name}`: {METRIC_CAVEATS[name]}" in md
    assert "### default" in md and "### kueue" in md
    assert "not ranked" in md
    assert "WARNING" not in md
    assert "identical workload inputs: **True**" in md
    header = next(line for line in md.splitlines() if line.startswith("| metric |"))
    assert header == "| metric | default | kueue | provenance |"
