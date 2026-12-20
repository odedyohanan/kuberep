"""Synthetic CPU and memory usage profiles for pods on KWOK virtual nodes.

Python twin of the CEL expressions in ``catalog/kwok/usage.yaml``. The profile parameters are
written to pod annotations (KWOK evaluates them live) and kept in the workload file, so usage can be
recomputed offline without depending on scrape timing. All randomness belongs to the workload
generator; KWOK only evaluates a deterministic function.

Units: CPU in millicores, memory in MiB. t = seconds since the pod's creationTimestamp (time spent
Pending counts).

  constant: u(t) = base
  ramp:     u(t) = base + (peak - base) * min(t / period_s, 1)
  square:   u(t) = peak if floor(t) mod period_s < on_s else base
"""

from __future__ import annotations

import math
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

USAGE_PREFIX = "usage.kuberep.dev/"
ProfileKind = Literal["constant", "ramp", "square"]
Resource = Literal["cpu", "mem"]


def usage_key(resource: Resource, field: str) -> str:
    return f"{USAGE_PREFIX}{resource}-{field}"


class UsageProfile(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    profile: ProfileKind = "constant"
    base: float = Field(ge=0)
    peak: float = Field(default=0, ge=0)
    period_s: int = Field(default=1, ge=1)
    on_s: int = Field(default=0, ge=0)

    @model_validator(mode="after")
    def _check(self) -> UsageProfile:
        if self.profile == "square" and self.on_s > self.period_s:
            raise ValueError("square profile: on_s must be <= period_s")
        return self

    def value_at(self, t: float) -> float:
        """Usage at pod age t seconds (same arithmetic as the CEL expression)."""
        if self.profile == "ramp":
            frac = t / self.period_s if t < self.period_s else 1.0
            return self.base + (self.peak - self.base) * frac
        if self.profile == "square":
            return self.peak if (math.floor(t) % self.period_s) < self.on_s else self.base
        return self.base

    def annotations(self, resource: Resource) -> dict[str, str]:
        """All five annotations for one resource (the CEL expression relies on all being present)."""
        return {
            usage_key(resource, "profile"): self.profile,
            usage_key(resource, "base"): _num(self.base),
            usage_key(resource, "peak"): _num(self.peak),
            usage_key(resource, "period-s"): str(self.period_s),
            usage_key(resource, "on-s"): str(self.on_s),
        }


class Usage(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    cpu: UsageProfile | None = None  # millicores
    memory: UsageProfile | None = None  # MiB

    def annotations(self) -> dict[str, str]:
        out: dict[str, str] = {}
        if self.cpu:
            out |= self.cpu.annotations("cpu")
        if self.memory:
            out |= self.memory.annotations("mem")
        return out


def _num(x: float) -> str:
    """Compact decimal string that CEL's double() parses (no exponent notation)."""
    s = f"{x:.6f}".rstrip("0").rstrip(".")
    return s or "0"
