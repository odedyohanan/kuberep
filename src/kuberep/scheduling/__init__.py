"""Scheduling stack registry.

Built-in stacks are registered here. Users add their own stacks (custom schedulers, plugins,
admission systems) without modifying KubeREP by either:
  * a Python entry point in group ``kuberep.stacks`` pointing at a SchedulingStack subclass, or
  * ``KUBEREP_PLUGINS=module1,module2`` - modules imported at startup that call ``register()``.
See docs/extending.md.
"""

from __future__ import annotations

import importlib
import os
from importlib.metadata import entry_points

from ..errors import CatalogError
from .base import JobTimes, RenderContext, Rendered, SchedulingStack
from .default import DefaultStack

STACKS: dict[str, type[SchedulingStack]] = {}


def register(cls: type[SchedulingStack]) -> type[SchedulingStack]:
    STACKS[cls.NAME] = cls
    return cls


register(DefaultStack)


def _discover_builtin() -> None:
    """Built-in stack modules (scheduling/stack_*.py) register themselves on import."""
    import pkgutil

    for m in pkgutil.iter_modules(__path__):
        if m.name.startswith("stack_"):
            importlib.import_module(f"{__name__}.{m.name}")


_discover_builtin()

_loaded = False


def load_plugins() -> None:
    global _loaded
    if _loaded:
        return
    _loaded = True
    for ep in entry_points(group="kuberep.stacks"):
        register(ep.load())
    # KUBEREP_PLUGINS modules may register stacks, scenario runners and collectors.
    for mod in filter(None, os.environ.get("KUBEREP_PLUGINS", "").split(",")):
        importlib.import_module(mod.strip())


def get_stack(name: str) -> SchedulingStack:
    load_plugins()
    if name not in STACKS:
        raise CatalogError(f"unknown scheduling stack '{name}'", hint=f"available: {', '.join(sorted(STACKS))}")
    return STACKS[name]()


__all__ = ["STACKS", "JobTimes", "RenderContext", "Rendered", "SchedulingStack", "get_stack", "register"]
