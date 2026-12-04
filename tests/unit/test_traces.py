"""Trace catalog, adapters, normalization, determinism and missing-field handling (no cluster, no network)."""

from __future__ import annotations

import hashlib
import json
import textwrap
from pathlib import Path

import pytest

from kuberep.catalog import Catalog
from kuberep.config import parse
from kuberep.errors import ConfigError
from kuberep.traces import load_workload, read_records, store, validate_traces
from kuberep.traces.store import TraceIntegrityError
from kuberep.workloads.model import BatchWorkload

# Pinned fingerprint of the bundled synthetic fixture with its catalog defaults. If this changes, the
# normalization of existing traces changed: bump the generator version and document it in docs/traces.md.
SYNTHETIC_SMALL_CHECKSUM = "df895d7f8ade"


@pytest.fixture(autouse=True)
def _isolated_home(tmp_path, monkeypatch):
    monkeypatch.setenv("KUBEREP_HOME", str(tmp_path / "home"))
    monkeypatch.delenv("KUBEREP_CATALOG_PATH", raising=False)


@pytest.fixture(scope="module")
def cat() -> Catalog:
    return Catalog.load()


def _custom_catalog(tmp_path: Path, csv_text: str, *, fmt: str = "kuberep-jobs", extra: str = "",
                    source_extra: str = "") -> Catalog:
    d = tmp_path / "cat" / "traces"
    d.mkdir(parents=True, exist_ok=True)
    data = d / "t.csv"
    data.write_text(textwrap.dedent(csv_text).lstrip())
    digest = hashlib.sha256(data.read_bytes()).hexdigest()
    (d / "t.yaml").write_text(textwrap.dedent(f"""
        apiVersion: kuberep.dev/v1alpha1
        kind: Trace
        metadata: {{name: custom}}
        spec:
          format: {fmt}
          dataset: test
          version: "1"
          license: MIT
          attribution: test fixture
          source: {{file: t.csv, sha256: {digest}{source_extra}}}
    """) + textwrap.indent(textwrap.dedent(extra), "  "))
    return Catalog.load(extra_dirs=[tmp_path / "cat"])


GOOD = """\
    id,submit_s,duration_s,cpu,memory,gpus,replicas
    a,0,10,500m,512Mi,0,1
    b,5,20,1,1Gi,1,2
    c,9,30,2,2Gi,0,1
"""


# ------------------------------------------------------------------ catalog


def test_catalog_entries_validate(cat):
    assert {"synthetic-small", "alibaba-gpu-v2020-sample", "google-2011-sample", "alibaba-gpu-v2020",
            "google-2011-task-events-part0", "alibaba-gpu-v2023-openb", "azure-llm-code-2023"} <= set(cat.traces)
    assert validate_traces(cat) == []


def test_every_entry_has_license_attribution_and_pin(cat):
    for name, t in cat.traces.items():
        assert t.spec.license and t.spec.attribution, name
        assert len(t.spec.source.sha256) == 64, name
        if store.is_bundled(t):
            assert t.spec.redistributable, f"{name}: bundled data must be redistributable"


def test_bundled_fixtures_are_small_and_checksums_stable(cat):
    for name, t in cat.traces.items():
        if not store.is_bundled(t):
            continue
        p = store.local_path(t, cat.trace_dirs[name])
        assert p.stat().st_size < 100 * 1024, name
        assert p.stat().st_size == t.spec.source.size_bytes, name
        assert store.sha256_file(p) == t.spec.source.sha256, name


def test_trace_source_requires_exactly_one_origin():
    doc = {"apiVersion": "kuberep.dev/v1alpha1", "kind": "Trace", "metadata": {"name": "x"},
           "spec": {"format": "kuberep-jobs", "dataset": "d", "version": "1", "license": "MIT", "attribution": "a",
                    "source": {"file": "a.csv", "url": "https://example.invalid/a.csv", "sha256": "0" * 64}}}
    with pytest.raises(ConfigError, match="exactly one"):
        parse(doc)


# ------------------------------------------------------------------ adapters


def test_synthetic_fixture_parses(cat):
    recs = read_records("synthetic-small", catalog=cat)
    assert len(recs) == 60
    r = recs[0]
    assert r.raw_id == "syn-000" and r.row == 2
    assert r.cpu_cores == 2.0 and r.memory_bytes == 4 * 1024**3 and r.gpus == 0 and r.replicas == 1
    assert r.priority is None and r.queue is None  # empty optional cells stay missing


def test_alibaba_v2020_units(cat):
    recs = read_records("alibaba-gpu-v2020-sample", catalog=cat)
    assert len(recs) == 300
    r = next(x for x in recs if x.raw["plan_gpu"] == "50.0" and x.raw["plan_cpu"] == "600.0")
    assert r.cpu_cores == 6.0 and r.gpus == 0.5
    assert r.memory_bytes == pytest.approx(float(r.raw["plan_mem"]) * 1024**3)
    assert r.duration_s == float(r.raw["end_time"]) - float(r.raw["start_time"])
    assert r.arrival_s == float(r.raw["start_time"])
    assert sum(1 for x in recs if x.gpus is None) == 44  # empty plan_gpu is missing, not 0


def test_google_2011_aggregates_events(cat):
    recs = read_records("google-2011-sample", catalog=cat)
    assert len(recs) == 120
    r = recs[0]
    assert r.arrival_s == pytest.approx(r.raw["submit_time_us"] / 1e6)
    assert r.duration_s == pytest.approx((r.raw["finish_time_us"] - r.raw["schedule_time_us"]) / 1e6)
    assert r.cpu_cores == pytest.approx(float(r.raw["cpu_request"]) * 32)
    assert r.gpus is None  # no GPU column in the dataset -> explicit catalog default


def test_schema_mismatch_rejected(tmp_path):
    c = _custom_catalog(tmp_path, "id,submit_s,cpu\na,0,1\n")
    with pytest.raises(ConfigError, match="schema mismatch.*missing"):
        load_workload("custom", catalog=c)


def test_malformed_number_rejected_with_line(tmp_path):
    c = _custom_catalog(tmp_path, GOOD.replace("b,5,20", "b,five,20"))
    with pytest.raises(ConfigError, match="line 3.*submit_s"):
        load_workload("custom", catalog=c)


def test_unknown_adapter_option_rejected(tmp_path):
    c = _custom_catalog(tmp_path, GOOD, extra="options: {bogus: 1}\n")
    with pytest.raises(ConfigError, match="no option"):
        load_workload("custom", catalog=c)


# ------------------------------------------------------------------ missing fields


MISSING_DURATION = GOOD.replace("b,5,20,", "b,5,,")


def test_missing_field_rejected_by_default(tmp_path):
    c = _custom_catalog(tmp_path, MISSING_DURATION)
    with pytest.raises(ConfigError, match=r"duration_s: 1 row\(s\), first at line\(s\) \[3\]"):
        load_workload("custom", catalog=c)


def test_missing_field_explicit_default_recorded(tmp_path):
    c = _custom_catalog(tmp_path, MISSING_DURATION)
    wl = load_workload("custom", {"defaults": {"duration_s": 7}}, catalog=c)
    job_b = next(j for j in wl.jobs if j.source["raw_id"] == "b")
    assert job_b.duration_s == 7 and job_b.source["defaulted"] == ["duration_s"]
    assert wl.provenance["normalization"]["counts"]["defaults_applied:duration_s"] == 1
    assert any("duration_s" in a and "explicit default 7" in a for a in wl.provenance["assumptions"])
    assert all("defaulted" not in j.source for j in wl.jobs if j.source["raw_id"] != "b")


def test_missing_field_skip_counted(tmp_path):
    c = _custom_catalog(tmp_path, MISSING_DURATION)
    wl = load_workload("custom", {"on_missing": "skip"}, catalog=c)
    assert [j.source["raw_id"] for j in wl.jobs] == ["a", "c"]
    counts = wl.provenance["normalization"]["counts"]
    assert counts["skipped_missing:duration_s"] == 1 and counts["skipped_rows"] == 1


def test_arrival_can_never_be_defaulted(tmp_path):
    c = _custom_catalog(tmp_path, GOOD.replace("c,9,", "c,,"))
    with pytest.raises(ConfigError, match="unknown default"):
        load_workload("custom", {"defaults": {"arrival_s": 0}}, catalog=c)
    with pytest.raises(ConfigError, match="arrival_s"):
        load_workload("custom", {"defaults": {"duration_s": 1}}, catalog=c)


def test_invalid_values_treated_as_missing(tmp_path):
    c = _custom_catalog(tmp_path, GOOD.replace("b,5,20,1,1Gi,1,2", "b,5,-3,1,1Gi,1,0"))
    with pytest.raises(ConfigError, match="duration_s.*replicas|replicas.*duration_s"):
        load_workload("custom", catalog=c)


def test_azure_requires_explicit_defaults(cat, tmp_path, monkeypatch):
    # use a tiny local copy instead of the network
    t = cat.trace("azure-llm-code-2023")
    body = "TIMESTAMP,ContextTokens,GeneratedTokens\n2023-11-16 18:17:03.9799600,4808,10\n" \
           "2023-11-16 18:17:05.0319600,3180,8\n"
    c = _custom_catalog(tmp_path, body, fmt="azure-llm-inference")
    with pytest.raises(ConfigError, match="cpu: 2 row"):
        load_workload("custom", catalog=c)
    wl = load_workload("custom", {"defaults": {"duration_s": 5, "cpu": "500m", "memory": "1Gi", "gpus": 0}},
                       catalog=c)
    assert [j.arrival_s for j in wl.jobs] == [0.0, 1.052]
    assert wl.jobs[0].cpu == "500m" and wl.jobs[0].memory == "1024Mi"
    assert t.spec.assumptions  # the catalog entry documents why


# ------------------------------------------------------------------ normalization


def test_compression_gap_and_duration_clipping(tmp_path):
    csv = """\
        id,submit_s,duration_s,cpu,memory,gpus,replicas
        a,100,100,1,1Gi,0,1
        b,110,1000,1,1Gi,0,1
        c,1110,5,1,1Gi,0,1
    """
    c = _custom_catalog(tmp_path, csv)
    wl = load_workload("custom", {"compression": 10, "max_gap_s": 20, "max_duration_s": 50,
                                  "min_duration_s": 1}, catalog=c)
    assert [j.arrival_s for j in wl.jobs] == [0.0, 1.0, 21.0]  # 100 s gap collapsed to 20
    assert [j.duration_s for j in wl.jobs] == [10.0, 50.0, 1.0]
    counts = wl.provenance["normalization"]["counts"]
    assert counts["gaps_collapsed"] == 1 and counts["durations_clipped_to_max"] == 1
    assert counts["durations_raised_to_min"] == 1


def test_window_and_first_sampling(tmp_path):
    c = _custom_catalog(tmp_path, GOOD)
    wl = load_workload("custom", {"window_start_s": 4, "window_s": 6, "sample": "first", "max_jobs": 5},
                       catalog=c)
    assert [j.source["raw_id"] for j in wl.jobs] == ["b", "c"]
    assert wl.jobs[0].arrival_s == 0.0 and wl.jobs[1].arrival_s == 4.0


def test_resource_conversion_and_gpu_rounding(tmp_path):
    csv = """\
        id,submit_s,duration_s,cpu,memory,gpus,replicas
        a,0,10,0.0001,1000000,0.5,9
    """
    c = _custom_catalog(tmp_path, csv)
    wl = load_workload("custom", {"max_replicas": 4}, catalog=c)
    j = wl.jobs[0]
    assert j.cpu == "1m" and j.memory == "1Mi" and j.gpus == 1 and j.replicas == 4
    assert load_workload("custom", {"gpu_rounding": "floor"}, catalog=c).jobs[0].gpus == 0
    with pytest.raises(ConfigError, match="fractional GPU"):
        load_workload("custom", {"gpu_rounding": "reject"}, catalog=c)
    wl2 = load_workload("custom", {"cpu_scale": 10000, "memory_scale": 2}, catalog=c)
    assert wl2.jobs[0].cpu == "1000m" and wl2.jobs[0].memory == "2Mi"


def test_invalid_normalization_parameter(cat):
    with pytest.raises(ConfigError, match="compression"):
        load_workload("synthetic-small", {"compression": 0}, catalog=cat)


def test_trace_workload_shape(cat):
    wl = load_workload("alibaba-gpu-v2020-sample", seed=3, catalog=cat)
    assert wl.kind == "trace-derived" and wl.seed == 3
    assert wl.generator == "kuberep.traces/alibaba-gpu-v2020-task/v1"
    assert len(wl.jobs) == 50 and wl.jobs[0].arrival_s == 0.0
    assert [j.arrival_s for j in wl.jobs] == sorted(j.arrival_s for j in wl.jobs)
    p = wl.provenance
    assert p["license"] == "CC-BY-4.0" and p["raw"]["sha256_verified"] is True
    assert p["raw"]["retrieval_origin"] == "bundled" and p["citation"]
    for j in wl.jobs:  # raw columns preserved, separate from the normalized fields
        assert set(j.source["raw"]) >= {"job_name", "plan_cpu", "start_time"}
        assert j.replicas <= 4 and j.duration_s <= 120


# ------------------------------------------------------------------ determinism


def test_same_seed_same_checksum(cat):
    for name in ("synthetic-small", "alibaba-gpu-v2020-sample", "google-2011-sample"):
        a = load_workload(name, {"max_jobs": 20}, seed=42, catalog=cat)
        b = load_workload(name, {"max_jobs": 20}, seed=42, catalog=cat)
        assert a.checksum() == b.checksum(), name
        assert a.to_jsonl() == b.to_jsonl(), name


def test_different_seed_different_checksum_when_sampling(cat):
    a = load_workload("alibaba-gpu-v2020-sample", seed=1, catalog=cat)
    b = load_workload("alibaba-gpu-v2020-sample", seed=2, catalog=cat)
    assert a.provenance["seed_effective"] and b.provenance["seed_effective"]
    assert a.checksum() != b.checksum()
    g1 = load_workload("google-2011-sample", {"max_jobs": 30}, seed=1, catalog=cat)
    g2 = load_workload("google-2011-sample", {"max_jobs": 30}, seed=2, catalog=cat)
    assert g1.checksum() != g2.checksum()


def test_seed_ineffective_without_random_sampling(cat):
    a = load_workload("synthetic-small", seed=1, catalog=cat)
    b = load_workload("synthetic-small", seed=2, catalog=cat)
    assert a.checksum() == b.checksum() and a.provenance["seed_effective"] is False
    assert a.checksum().startswith(SYNTHETIC_SMALL_CHECKSUM)


def test_normalization_parameters_change_checksum(cat):
    a = load_workload("google-2011-sample", seed=1, catalog=cat)
    b = load_workload("google-2011-sample", {"compression": 20}, seed=1, catalog=cat)
    assert a.checksum() != b.checksum()


# ------------------------------------------------------------------ storage / fetch


def test_bundled_checksum_mismatch_detected(tmp_path):
    c = _custom_catalog(tmp_path, GOOD)
    (tmp_path / "cat" / "traces" / "t.csv").write_text(GOOD.replace("a,0", "a,1"))
    with pytest.raises(TraceIntegrityError, match="sha256 mismatch"):
        load_workload("custom", catalog=c)


def test_remote_trace_never_downloads_implicitly(cat, monkeypatch):
    import urllib.request

    def boom(*a, **k):
        raise AssertionError("network access attempted")

    monkeypatch.setattr(urllib.request, "urlopen", boom)
    with pytest.raises(ConfigError, match="not in the local cache") as ei:
        load_workload("google-2011-task-events-part0", catalog=cat)
    assert "kuberep traces fetch google-2011-task-events-part0" in str(ei.value)


def _remote_catalog(tmp_path: Path, payload: bytes, sha: str) -> Catalog:
    src = tmp_path / "upstream" / "remote.csv"
    src.parent.mkdir(parents=True, exist_ok=True)
    src.write_bytes(payload)
    d = tmp_path / "rcat" / "traces"
    d.mkdir(parents=True, exist_ok=True)
    (d / "r.yaml").write_text(textwrap.dedent(f"""
        apiVersion: kuberep.dev/v1alpha1
        kind: Trace
        metadata: {{name: remote}}
        spec:
          format: kuberep-jobs
          dataset: test
          version: "1"
          license: MIT
          attribution: test
          source: {{url: "{src.as_uri()}", sha256: "{sha}", size_bytes: {len(payload)}}}
    """))
    return Catalog.load(extra_dirs=[tmp_path / "rcat"])


def test_fetch_verifies_and_caches(tmp_path):
    payload = textwrap.dedent(GOOD).encode()
    c = _remote_catalog(tmp_path, payload, hashlib.sha256(payload).hexdigest())
    t = c.trace("remote")
    assert not store.is_available(t, None)
    path = store.fetch(t)
    assert path.is_file() and str(path).startswith(str(store.traces_home()))
    meta = json.loads((path.parent / "retrieval.json").read_text())
    assert meta["sha256"] == t.spec.source.sha256 and meta["retrieved_at"]
    wl = load_workload("remote", catalog=c)
    assert len(wl.jobs) == 3 and wl.provenance["raw"]["retrieval_origin"] == "downloaded"


def test_fetch_rejects_checksum_mismatch(tmp_path):
    payload = textwrap.dedent(GOOD).encode()
    c = _remote_catalog(tmp_path, payload, "0" * 64)
    t = c.trace("remote")
    with pytest.raises(TraceIntegrityError, match="does not match"):
        store.fetch(t)
    assert not store.cached_path(t).exists()
    assert not list(store.cache_dir(t).glob("*.part"))


def test_gzip_and_tar_sources(tmp_path):
    import gzip
    import io
    import tarfile

    body = textwrap.dedent(GOOD).encode()
    for kind in ("gzip", "tar.gz"):
        d = tmp_path / kind / "traces"
        d.mkdir(parents=True)
        if kind == "gzip":
            f = d / "t.csv.gz"
            f.write_bytes(gzip.compress(body))
            extra = ", compression: gzip"
        else:
            f = d / "t.tar.gz"
            with tarfile.open(f, "w:gz") as tf:
                info = tarfile.TarInfo("inner.csv")
                info.size = len(body)
                tf.addfile(info, io.BytesIO(body))
            extra = ", compression: tar.gz, member: inner.csv"
        sha = hashlib.sha256(f.read_bytes()).hexdigest()
        (d / "t.yaml").write_text(
            "apiVersion: kuberep.dev/v1alpha1\nkind: Trace\nmetadata: {name: z}\nspec:\n  format: kuberep-jobs\n"
            "  dataset: d\n  version: '1'\n  license: MIT\n  attribution: a\n"
            f"  source: {{file: {f.name}, sha256: {sha}{extra}}}\n")
        wl = load_workload("z", catalog=Catalog.load(extra_dirs=[tmp_path / kind]))
        assert len(wl.jobs) == 3, kind


# ------------------------------------------------------------------ file round trip / scenario wiring


def test_normalized_workload_round_trips_as_file_source(cat, tmp_path):
    wl = load_workload("google-2011-sample", seed=5, catalog=cat)
    p = tmp_path / "wl.json"
    p.write_text(json.dumps(wl.model_dump(mode="json")))
    again = BatchWorkload.model_validate(json.loads(p.read_text()))
    assert again.checksum() == wl.checksum()


def test_trace_replay_scenario_parameters(cat):
    sc = cat.scenario("trace-replay")
    assert sc.spec.type == "batch"
    params = sc.resolve_parameters({"trace": "google-2011-sample", "max_jobs": 5})
    wl = load_workload(params["trace"], params, seed=1, catalog=cat)
    assert len(wl.jobs) == 5
    smoke = sc.resolve_parameters(None, smoke=True)
    assert smoke["max_jobs"] == 10


def test_jobs_parameter_bounds_trace_for_other_batch_scenarios(cat):
    wl = load_workload("synthetic-small", {"jobs": 7, "arrival_pattern": "burst"}, seed=1, catalog=cat)
    assert len(wl.jobs) == 7
    assert "max_jobs taken from scenario parameter jobs=7" in wl.provenance["normalization"]["notes"]
