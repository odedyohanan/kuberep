"""Seeded synthetic batch workload generation (stdlib ``random`` only; fully deterministic).

Arrival patterns:
  fixed    - one job every ``interval_s``
  poisson  - exponential inter-arrival times with mean ``interval_s`` (seeded)
  burst    - ``bursts`` groups of jobs arriving together, ``burst_gap_s`` apart
  all-at-once - every job arrives at t=0

Workload classes are given as a list of dicts with a ``weight`` and any Job fields, e.g.
  [{"name": "small", "weight": 3, "cpu": "500m", "gpus": 1, "duration_s": [20, 60]}, ...]
A two-element list for a numeric field means "uniform integer/float range" (seeded).
"""

from __future__ import annotations

import random
from typing import Any

from ..errors import ConfigError
from .model import BatchWorkload, Job

DEFAULT_CLASSES: list[dict[str, Any]] = [
    {"name": "small", "weight": 3, "cpu": "500m", "memory": "512Mi", "duration_s": [10, 30]},
    {"name": "large", "weight": 1, "cpu": "2", "memory": "4Gi", "duration_s": [30, 90]},
]

RANGE_FIELDS = {"duration_s", "replicas", "gpus", "priority"}


def _pick(rng: random.Random, value: Any) -> Any:
    if isinstance(value, list) and len(value) == 2 and all(isinstance(v, int | float) for v in value):
        lo, hi = value
        if isinstance(lo, int) and isinstance(hi, int):
            return rng.randint(lo, hi)
        return round(rng.uniform(lo, hi), 3)
    return value


def arrivals(pattern: str, n: int, rng: random.Random, interval_s: float, bursts: int, burst_gap_s: float):
    if pattern == "fixed":
        return [round(i * interval_s, 3) for i in range(n)]
    if pattern == "poisson":
        t, out = 0.0, []
        for _ in range(n):
            out.append(round(t, 3))
            t += rng.expovariate(1.0 / interval_s) if interval_s > 0 else 0.0
        return out
    if pattern == "burst":
        bursts = max(1, min(bursts, n))
        return [round((i * bursts // n) * burst_gap_s, 3) for i in range(n)]
    if pattern == "all-at-once":
        return [0.0] * n
    raise ConfigError(f"unknown arrival_pattern '{pattern}'", hint="fixed | poisson | burst | all-at-once")


def generate(
    *,
    jobs: int,
    seed: int,
    arrival_pattern: str = "poisson",
    interval_s: float = 1.0,
    bursts: int = 2,
    burst_gap_s: float = 10.0,
    classes: list[dict[str, Any]] | None = None,
    name: str = "synthetic",
    gang: bool = False,
) -> BatchWorkload:
    if jobs < 0:
        raise ConfigError("jobs must be >= 0")
    rng = random.Random(seed)
    classes = classes or DEFAULT_CLASSES
    weights = [float(c.get("weight", 1)) for c in classes]
    times = arrivals(arrival_pattern, jobs, rng, interval_s, bursts, burst_gap_s)
    out: list[Job] = []
    for i, t in enumerate(times):
        cls = rng.choices(classes, weights=weights, k=1)[0]
        fields = {k: _pick(rng, v) for k, v in cls.items() if k not in ("name", "weight")}
        unknown = set(fields) - set(Job.model_fields)
        if unknown:
            raise ConfigError(f"workload class '{cls.get('name')}' has unknown fields {sorted(unknown)}")
        job = Job(id=f"job-{i:04d}", arrival_s=t, workload_class=cls.get("name", "default"), **fields)
        if gang and job.min_available is None:
            job.min_available = job.replicas
        job.source = {"generator": "synthetic", "class": job.workload_class}
        out.append(job)
    return BatchWorkload(
        name=name,
        seed=seed,
        generator="kuberep.synthetic/v1",
        parameters={
            "jobs": jobs,
            "arrival_pattern": arrival_pattern,
            "interval_s": interval_s,
            "bursts": bursts,
            "burst_gap_s": burst_gap_s,
            "classes": classes,
            "gang": gang,
        },
        jobs=out,
        provenance={"type": "synthetic", "deterministic": True},
    )
