"""Resource awareness: estimate an environment's container memory and compare it with what the
Docker VM can still give.

Estimates come from a profile's measured ``spec.resources`` when present, else from the backend
model below. Every number in ``MODEL_MIB`` was measured with ``docker stats`` on the validation
host (see docs/resource-requirements.md); they are steady-state working-set sizes after the
environment became ready, rounded up. Estimates are deliberately coarse: their job is to stop an
obviously oversized environment before it starts swapping the VM, not to predict exact usage.

Profile ``spec.resources`` keys understood here (all optional, Kubernetes quantity strings):
  memory                    measured total for the profile's default topology (informational)
  memory_base               fixed part (control plane, system pods)
  memory_per_real_node      per kind worker container
  memory_per_virtual_node   per KWOK virtual node (apiserver/etcd/controller growth)
"""

from __future__ import annotations

import os
import re
from dataclasses import asdict, dataclass
from typing import Any

from .config import TopologySpec
from .errors import PrerequisiteError

SKIP_ENV = "KUBEREP_SKIP_RESOURCE_CHECK"

# Measured on macOS arm64 / Colima (8 CPU, 16 GiB VM), kind v0.33.0, kwokctl v0.8.0, K8s 1.36.
# Measured (docker stats, idle, 30 s after ready; docs/resource-requirements.md), then ~10-15 %
# headroom: kind 1 node 497-502 MiB, 3 nodes 746 MiB; hybrid 10/100/300 virtual nodes
# 595/651/703 MiB; kwok 50/200 virtual nodes 310/357 MiB (434 MiB with 233 running pods).
MODEL_MIB: dict[str, dict[str, float]] = {
    "kind": {"base": 560, "per_real_node": 140, "per_virtual_node": 0},
    "hybrid": {"base": 660, "per_real_node": 140, "per_virtual_node": 1},
    "kwok": {"base": 350, "per_real_node": 0, "per_virtual_node": 1},
}

_Q = re.compile(r"^\s*([0-9.]+)\s*(Ki|Mi|Gi|Ti|K|M|G|T)?\s*$")
_F = {None: 1 / 2**20, "Ki": 1 / 1024, "Mi": 1, "Gi": 1024, "Ti": 1024**2,
      "K": 1e3 / 2**20, "M": 1e6 / 2**20, "G": 1e9 / 2**20, "T": 1e12 / 2**20}


def to_mib(quantity: str) -> float:
    """Kubernetes-style memory quantity -> MiB (``"1.5Gi"`` -> 1536)."""
    m = _Q.match(str(quantity))
    if not m:
        raise ValueError(f"invalid memory quantity '{quantity}'")
    return float(m.group(1)) * _F[m.group(2)]


@dataclass
class Estimate:
    memory_mib: float
    basis: str
    real_nodes: int
    virtual_nodes: int


def estimate(backend: str, topology: TopologySpec, resources: dict[str, str] | None = None) -> Estimate | None:
    """Estimated steady-state container memory of an environment (None for 'existing')."""
    model = MODEL_MIB.get(backend)
    if model is None:
        return None
    res = resources or {}
    real, virtual = topology.total("real"), topology.total("virtual")

    def pick(key: str, model_key: str) -> tuple[float, bool]:
        if key in res:
            return to_mib(res[key]), True
        return model[model_key], False

    base, b1 = pick("memory_base", "base")
    per_real, b2 = pick("memory_per_real_node", "per_real_node")
    per_virtual, b3 = pick("memory_per_virtual_node", "per_virtual_node")
    basis = "profile resources" if (b1 or b2 or b3) else f"built-in model for backend '{backend}'"
    return Estimate(round(base + real * per_real + virtual * per_virtual), basis, real, virtual)


@dataclass
class DockerCapacity:
    total_mib: float
    used_mib: float
    cpus: int

    @property
    def available_mib(self) -> float:
        return max(0.0, self.total_mib - self.used_mib)


def docker_capacity() -> DockerCapacity | None:
    """Docker VM memory and what running containers already use; None if unknown."""
    from .backends import docker

    info = docker.info()
    if not info or not info.get("MemTotal"):
        return None
    used = sum(s.memory_bytes for s in docker.stats())
    return DockerCapacity(total_mib=info["MemTotal"] / 2**20, used_mib=used / 2**20, cpus=int(info.get("NCPU") or 0))


def preflight(backend: str, topology: TopologySpec, resources: dict[str, str] | None = None,
              capacity: DockerCapacity | None = None, *, probe: bool = True) -> dict[str, Any]:
    """Compare the estimate with free Docker memory. Raises PrerequisiteError if it cannot fit.

    Never blocks when either side is unknown (no estimate, docker info unavailable) or when
    ``KUBEREP_SKIP_RESOURCE_CHECK=1`` is set.
    """
    est = estimate(backend, topology, resources)
    if capacity is None and probe and est is not None:
        capacity = docker_capacity()
    report: dict[str, Any] = {"estimate": asdict(est) if est else None,
                              "docker": None if capacity is None else {
                                  "total_mib": round(capacity.total_mib), "used_mib": round(capacity.used_mib),
                                  "available_mib": round(capacity.available_mib), "cpus": capacity.cpus}}
    if est is None or capacity is None:
        report["result"] = "unknown"
        return report
    if est.memory_mib <= capacity.available_mib:
        report["result"] = "ok"
        return report
    report["result"] = "insufficient"
    if os.environ.get(SKIP_ENV) == "1":
        report["result"] = "insufficient-skipped"
        return report
    too_big_for_vm = est.memory_mib > capacity.total_mib
    raise PrerequisiteError(
        f"environment needs ~{est.memory_mib:.0f} MiB of container memory ({est.basis}: "
        f"{est.real_nodes} real / {est.virtual_nodes} virtual nodes) but the Docker VM "
        + (f"only has {capacity.total_mib:.0f} MiB in total" if too_big_for_vm else
           f"has only {capacity.available_mib:.0f} MiB free ({capacity.used_mib:.0f} of "
           f"{capacity.total_mib:.0f} MiB used by running containers)"),
        hint=("reduce the topology (e.g. -t fleet.count=50), stop other environments (`kuberep status --all`, "
              "`kuberep stop`), or enlarge the Docker VM (e.g. `colima start --memory 16`). "
              f"Set {SKIP_ENV}=1 to start anyway."),
    )
