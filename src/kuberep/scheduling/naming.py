"""Kubernetes object naming for rendered workloads (compat shim).

Core provides ``SchedulingStack.object_name(job, ctx)`` (``<job.id>-<short run suffix>``) so object
names never collide across runs; the canonical id stays in the ``kuberep.dev/job`` label. This shim
uses it when available and falls back to the canonical id on older cores.
"""

from __future__ import annotations

from typing import Any


def object_name(stack: Any, job: Any, ctx: Any) -> str:
    fn = getattr(stack, "object_name", None)
    return fn(job, ctx) if callable(fn) else job.id
