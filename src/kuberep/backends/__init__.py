"""Infrastructure backends.

A backend owns cluster lifecycle only: create, start/stop, readiness, topology, diagnostics,
destroy. It never installs scheduling stacks or workloads (that is the job of components and
scenarios). Backends declare capabilities explicitly so invalid combinations are rejected
before any infrastructure is provisioned.

  kind     real container nodes (kind)                           -> real execution / networking
  kwok     standalone kwokctl cluster, virtual nodes only         -> large-scale control-plane sims
  hybrid   kind control plane + in-cluster KWOK controller        -> virtual nodes AND real system pods
  existing a user-supplied kubeconfig, explicit opt-in only       -> capabilities declared by user
"""

from __future__ import annotations

from ..config import Capability, TopologySpec
from .base import Backend
from .existing import ExistingBackend
from .hybrid import HybridBackend
from .kind import KindBackend
from .kwok import KwokBackend

BACKENDS: dict[str, type[Backend]] = {
    "kind": KindBackend,
    "kwok": KwokBackend,
    "hybrid": HybridBackend,
    "existing": ExistingBackend,
}


def backend_capabilities(name: str, topology: TopologySpec | None = None) -> set[Capability]:
    cls = BACKENDS[name]
    caps = set(cls.CAPABILITIES)
    if topology is not None and topology.virtual_pools and any(p.gpus for p in topology.virtual_pools):
        if Capability.VIRTUAL_NODES in caps:
            caps.add(Capability.VIRTUAL_GPUS)
    return caps


__all__ = ["BACKENDS", "Backend", "backend_capabilities"]
