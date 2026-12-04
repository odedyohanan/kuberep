"""Functional checks: prove a component works by exercising it through the API.

Each check returns a short human-readable evidence string or raises ComponentError.
Scheduling-stack checks live next to their stack adapters and register here on import.
"""

from __future__ import annotations

from ..config import Component
from ..errors import ComponentError
from ..kube import Kube
from . import functional_check


@functional_check("crds-established")
def crds_established(kube: Kube, comp: Component) -> str:
    for crd in comp.spec.readiness.crds:
        obj = kube.ext.read_custom_resource_definition(crd)
        ok = any(c.type == "Established" and c.status == "True" for c in obj.status.conditions or [])
        if not ok:
            raise ComponentError(f"CRD {crd} not Established")
    return f"{len(comp.spec.readiness.crds)} CRDs established"


# Stack-specific checks (volcano/kueue/...) register on import.
from ..scheduling import checks as _stack_checks  # noqa: E402,F401
