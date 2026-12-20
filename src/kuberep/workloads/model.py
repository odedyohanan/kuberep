"""Canonical workload representation.

A ``BatchWorkload`` is a *batch job arrival workload* (concept 2 in the spec): an ordered list
of jobs with arrival offsets, resource requests, durations and scheduling hints. It is the
deterministic experiment input; scheduling-stack adapters translate it into stack-specific
Kubernetes objects (Job, Volcano Job, Kueue-managed Job, ...) without dropping semantics
silently - unsupported fields are reported as ``semantic_notes``.

``kind`` of a workload records which concept it represents:
  api-objects | batch-arrivals | simulated-compute | real-compute | network-traffic | trace-derived
"""

from __future__ import annotations

import hashlib
import json
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from .usage import Usage

WorkloadKind = Literal[
    "api-objects", "batch-arrivals", "simulated-compute", "real-compute", "network-traffic", "trace-derived"
]


class Job(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    arrival_s: float = Field(ge=0)
    workload_class: str = "default"
    replicas: int = Field(1, ge=1)  # pods per job (parallelism)
    min_available: int | None = None  # gang size; None -> no gang requirement
    cpu: str = "100m"  # per pod request
    memory: str = "128Mi"
    cpu_limit: str | None = None  # per pod limit; None -> no limit
    memory_limit: str | None = None
    gpus: int = 0
    gpu_resource: str = "nvidia.com/gpu"
    extended: dict[str, str] = Field(default_factory=dict)
    duration_s: float = Field(10, ge=0)  # simulated runtime (KWOK) or sleep time (real)
    priority: int | None = None  # maps to a PriorityClass value bucket
    priority_class: str | None = None
    queue: str | None = None
    node_selector: dict[str, str] = Field(default_factory=dict)
    source: dict[str, Any] = Field(default_factory=dict)  # provenance (trace row, generator)
    # "job": a batch/v1 Job (or the stack's job object); "pod": one bare pod, no job controller.
    object: Literal["job", "pod"] = "job"
    usage: Usage | None = None  # synthetic usage on KWOK virtual nodes

    @model_validator(mode="after")
    def _check(self) -> Job:
        if self.object == "pod" and (self.replicas != 1 or (self.min_available or 0) > 1):
            raise ValueError(f"job {self.id}: object 'pod' needs replicas 1 and no gang (min_available)")
        return self


# Fields added after workloads were first fingerprinted: left out of the canonical form while unset,
# so existing workload checksums stay stable.
_OPTIONAL_DEFAULTS: dict[str, Any] = {"cpu_limit": None, "memory_limit": None, "object": "job", "usage": None}


def canonical(job: Job) -> dict[str, Any]:
    d = job.model_dump(mode="json", exclude_none=False)
    for k, default in _OPTIONAL_DEFAULTS.items():
        if d.get(k) == default:
            d.pop(k, None)
    return d


class BatchWorkload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str
    kind: WorkloadKind = "batch-arrivals"
    seed: int | None = None
    generator: str
    parameters: dict[str, Any] = Field(default_factory=dict)
    jobs: list[Job]
    provenance: dict[str, Any] = Field(default_factory=dict)

    def checksum(self) -> str:
        """sha256 over the canonical JSON of the jobs - the reproducibility fingerprint."""
        payload = json.dumps([canonical(j) for j in self.jobs], sort_keys=True)
        return hashlib.sha256(payload.encode()).hexdigest()

    def to_jsonl(self) -> str:
        return "".join(json.dumps(canonical(j), sort_keys=True) + "\n" for j in self.jobs)

    def totals(self) -> dict[str, Any]:
        return {
            "jobs": len(self.jobs),
            "pods": sum(j.replicas for j in self.jobs),
            "gpus_requested": sum(j.gpus * j.replicas for j in self.jobs),
            "span_s": max((j.arrival_s for j in self.jobs), default=0.0),
        }
