"""Scenario runners. Every module in this package is imported so its runners self-register."""

import importlib
import pkgutil

from .base import RUNNERS, RunContext, ScenarioOutcome, ScenarioRunner, register_runner

for _m in pkgutil.iter_modules(__path__):
    if _m.name != "base":
        importlib.import_module(f"{__name__}.{_m.name}")

__all__ = ["RUNNERS", "RunContext", "ScenarioOutcome", "ScenarioRunner", "register_runner"]
