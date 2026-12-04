"""Intermediate, adapter-neutral trace record.

Adapters turn *raw* dataset rows into ``TraceRecord`` objects in canonical units
(seconds, CPU cores, bytes, GPU devices) and keep the untouched raw columns in ``raw``.
A field that the raw row does not provide is ``None`` - adapters never guess values.
The normalizer (``normalize.py``) then decides, explicitly and with provenance, whether a
missing field is filled from a declared default, the row is skipped, or the load fails.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

# Fields every canonical Job needs; a None here is "missing" and goes through the missing-field policy.
REQUIRED_FIELDS = ("arrival_s", "duration_s", "cpu_cores", "memory_bytes", "gpus", "replicas")


@dataclass(slots=True)
class TraceRecord:
    row: int  # 1-based line number in the raw file (header counts as line 1 when present)
    raw_id: str  # dataset identifier of the row/task (e.g. job_name/task_name)
    arrival_s: float | None = None  # absolute trace time in seconds
    duration_s: float | None = None
    cpu_cores: float | None = None
    memory_bytes: float | None = None
    gpus: float | None = None  # may be fractional (GPU sharing); rounding is a normalization step
    replicas: int | None = None
    priority: int | None = None
    queue: str | None = None
    workload_class: str | None = None
    gpu_model: str | None = None
    raw: dict[str, Any] = field(default_factory=dict)

    def missing(self) -> list[str]:
        return [f for f in REQUIRED_FIELDS if getattr(self, f) is None]


MISSING_TOKENS = ("", "nan", "null", "none", "na")


def num(value: Any) -> float | None:
    """Parse a numeric raw cell. Empty/blank/NaN -> None (missing, never 0); garbage -> ValueError."""
    if value is None:
        return None
    if isinstance(value, int | float):
        return float(value)
    s = str(value).strip()
    if s.lower() in MISSING_TOKENS:
        return None
    return float(s)  # raises ValueError for malformed cells; the reader adds the row number
