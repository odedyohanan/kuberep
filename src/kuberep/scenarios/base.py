"""Scenario execution contract.

A Scenario catalog entry declares parameters, required capabilities/components, completion
condition and timeout. The ``spec.type`` selects a runner class from RUNNERS. Runners receive a
RunContext and return a ScenarioOutcome; the Lab handles artifacts, diagnostics and cleanup.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, ClassVar

from ..config import Capability, Scenario, TopologySpec
from ..kube import Kube
from ..observe.metrics import Metric
from ..results import ArtifactWriter


@dataclass
class RunContext:
    kube: Kube
    scenario: Scenario
    params: dict[str, Any]
    seed: int | None
    run_id: str
    namespace: str
    timeout: float
    capabilities: set[Capability]
    topology: TopologySpec
    artifacts: ArtifactWriter
    stack: Any = None  # SchedulingStack | None
    env_dir: Path | None = None
    workload_source: str = "synthetic"
    trace: str | None = None
    deployed: list[dict[str, Any]] = field(default_factory=list)
    backend: Any = None


@dataclass
class ScenarioOutcome:
    status: str  # succeeded | failed | timeout
    metrics: list[Metric] = field(default_factory=list)
    semantic_notes: list[str] = field(default_factory=list)
    limitations: list[str] = field(default_factory=list)
    inputs: dict[str, Any] = field(default_factory=dict)
    error: str | None = None
    details: dict[str, Any] = field(default_factory=dict)


class ScenarioRunner(ABC):
    TYPE: ClassVar[str]

    @abstractmethod
    def run(self, ctx: RunContext) -> ScenarioOutcome: ...

    def cleanup(self, ctx: RunContext) -> None:
        """Delete run-labelled objects; called by the Lab even after failure/interrupt."""
        from ..safety import RUN_LABEL

        sel = f"{RUN_LABEL}={ctx.run_id}"
        for kind in ("jobs.batch", "deployments", "services", "pods", "configmaps"):
            ctx.kube.kubectl("delete", kind, "-n", ctx.namespace, "-l", sel, "--ignore-not-found",
                             "--wait=false", "--cascade=background", check=False, timeout=120)


RUNNERS: dict[str, type[ScenarioRunner]] = {}


def register_runner(cls: type[ScenarioRunner]) -> type[ScenarioRunner]:
    RUNNERS[cls.TYPE] = cls
    return cls
