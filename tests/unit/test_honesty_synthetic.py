"""Determinism of ``workloads.synthetic.generate``: the workload checksum is the reproducibility fingerprint."""

from __future__ import annotations

import random

import pytest

from kuberep.errors import ConfigError
from kuberep.workloads.synthetic import arrivals, generate

# Golden value: generate(jobs=20, seed=42) with default arguments. A change means seeded workloads (and
# therefore every recorded workload_checksum) are no longer reproducible across KubeREP versions.
GOLDEN_SEED42 = "0cd4d0a47a6eeb74d18d61551fb04c250e6a9aae5d35b38240122e4dafd73571"


def test_same_seed_same_checksum():
    a = generate(jobs=25, seed=7)
    b = generate(jobs=25, seed=7)
    assert a.checksum() == b.checksum()
    assert a.to_jsonl() == b.to_jsonl()


def test_different_seed_different_checksum():
    assert generate(jobs=25, seed=7).checksum() != generate(jobs=25, seed=8).checksum()


def test_golden_checksum_seed_42():
    assert generate(jobs=20, seed=42).checksum() == GOLDEN_SEED42


def test_checksum_independent_of_global_random_state():
    random.seed(1)
    a = generate(jobs=10, seed=3).checksum()
    random.seed(999)
    random.random()
    assert generate(jobs=10, seed=3).checksum() == a


def test_checksum_covers_job_content():
    w = generate(jobs=5, seed=1)
    before = w.checksum()
    w.jobs[2].cpu = "999"
    assert w.checksum() != before


@pytest.mark.parametrize("pattern", ["fixed", "poisson", "burst", "all-at-once"])
def test_every_arrival_mode_is_deterministic_and_seed_sensitive(pattern):
    kw = {"jobs": 12, "arrival_pattern": pattern, "interval_s": 2.0, "bursts": 3, "burst_gap_s": 5.0}
    a, b = generate(seed=11, **kw), generate(seed=11, **kw)
    assert a.checksum() == b.checksum()
    assert len(a.jobs) == 12
    times = [j.arrival_s for j in a.jobs]
    assert times == sorted(times) and times[0] == 0.0
    assert [j.id for j in a.jobs] == [f"job-{i:04d}" for i in range(12)]
    assert a.parameters["arrival_pattern"] == pattern
    # class picks/durations are seeded too, so another seed changes the workload in every mode
    assert generate(seed=12, **kw).checksum() != a.checksum()


def test_arrival_values_per_mode():
    rng = random.Random(0)
    assert arrivals("fixed", 4, rng, 1.5, 2, 10) == [0.0, 1.5, 3.0, 4.5]
    assert arrivals("burst", 6, rng, 1, 3, 10) == [0.0, 0.0, 10.0, 10.0, 20.0, 20.0]
    assert arrivals("burst", 2, rng, 1, 5, 10) == [0.0, 10.0]  # more bursts than jobs -> one job each
    assert arrivals("all-at-once", 3, rng, 1, 2, 10) == [0.0, 0.0, 0.0]
    p = arrivals("poisson", 50, random.Random(5), 2.0, 2, 10)
    assert p == arrivals("poisson", 50, random.Random(5), 2.0, 2, 10)
    assert p[0] == 0.0 and all(b >= a for a, b in zip(p, p[1:], strict=False))
    assert len(set(p)) > 40  # actually random gaps, not a fixed grid
    assert arrivals("poisson", 3, random.Random(5), 0.0, 2, 10) == [0.0, 0.0, 0.0]


def test_unknown_arrival_pattern_rejected():
    with pytest.raises(ConfigError, match="unknown arrival_pattern"):
        generate(jobs=1, seed=1, arrival_pattern="gaussian")


def test_class_ranges_weights_and_gang():
    classes = [{"name": "gpu", "weight": 1, "gpus": [1, 4], "replicas": [2, 3], "duration_s": [5.0, 6.0]},
               {"name": "never", "weight": 0, "cpu": "64"}]
    w = generate(jobs=30, seed=4, classes=classes, gang=True)
    assert {j.workload_class for j in w.jobs} == {"gpu"}
    for j in w.jobs:
        assert 1 <= j.gpus <= 4 and 2 <= j.replicas <= 3 and 5.0 <= j.duration_s <= 6.0
        assert j.min_available == j.replicas
        assert j.source == {"generator": "synthetic", "class": "gpu"}
    assert w.seed == 4 and w.provenance["deterministic"] is True


def test_unknown_class_field_rejected():
    with pytest.raises(ConfigError, match="unknown fields"):
        generate(jobs=1, seed=1, classes=[{"name": "x", "gpu": 1}])


def test_negative_jobs_rejected_and_zero_jobs_empty():
    with pytest.raises(ConfigError):
        generate(jobs=-1, seed=1)
    assert generate(jobs=0, seed=1).jobs == []
