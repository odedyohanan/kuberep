"""Metric values with explicit provenance.

provenance:
  measured     observed from a real system (API timestamps, client-side watch, real requests)
  derived      computed from measured values or from declared requests/capacity (not utilization)
  simulated    produced by a simulator (e.g. KWOK stage delays drive job completion)
  estimated    model-based approximation
  unavailable  not observable in this environment (value is None, reason explains why)
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from typing import Any, Literal

from pydantic import BaseModel

Provenance = Literal["measured", "derived", "simulated", "estimated", "unavailable"]


class Metric(BaseModel):
    name: str
    value: float | int | dict[str, Any] | list[Any] | None
    unit: str = ""
    provenance: Provenance
    source: str = ""
    description: str = ""
    samples: int | None = None
    reason: str | None = None  # why unavailable / caveats


def unavailable(name: str, reason: str, unit: str = "") -> Metric:
    return Metric(name=name, value=None, unit=unit, provenance="unavailable", reason=reason)


def percentile(values: Sequence[float], p: float) -> float | None:
    """Nearest-rank percentile (no interpolation): the smallest value >= p% of samples."""
    vals = sorted(v for v in values if v is not None)
    if not vals:
        return None
    k = max(1, math.ceil(p / 100.0 * len(vals)))
    return vals[k - 1]


def distribution(values: Sequence[float]) -> dict[str, float | int | None]:
    vals = [v for v in values if v is not None]
    if not vals:
        return {"count": 0, "min": None, "p50": None, "p95": None, "p99": None, "max": None, "mean": None}
    return {
        "count": len(vals),
        "min": round(min(vals), 4),
        "p50": round(percentile(vals, 50) or 0, 4),
        "p95": round(percentile(vals, 95) or 0, 4),
        "p99": round(percentile(vals, 99) or 0, 4),
        "max": round(max(vals), 4),
        "mean": round(sum(vals) / len(vals), 4),
    }
