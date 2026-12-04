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
    workload_file: str | None = None
    deployed: list[dict[str, Any]] = field(default_factory=list)
    backend: Any = None


@dataclass
class ScenarioOutcome:
    status: str  # succeeded | incomplete | failed | timeout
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

    CLEANUP_KINDS: ClassVar[tuple[str, ...]] = ("jobs.batch", "deployments", "services", "pods", "configmaps")

    def cleanup(self, ctx: RunContext) -> dict[str, Any]:
        """Delete run-labelled objects and wait (bounded) until their pods are gone, so the next run
        starts from a clean namespace. Called by the Lab even after failure/interrupt."""
        import time

        from ..safety import RUN_LABEL

        sel = f"{RUN_LABEL}={ctx.run_id}"
        t0 = time.monotonic()
        for kind in self.CLEANUP_KINDS:
            ctx.kube.kubectl("delete", kind, "-n", ctx.namespace, "-l", sel, "--ignore-not-found",
                             "--wait=false", "--cascade=background", check=False, timeout=120)
        remaining = -1
        while time.monotonic() - t0 < 120:
            remaining = len(ctx.kube.core.list_namespaced_pod(ctx.namespace, label_selector=sel).items)
            if remaining == 0:
                break
            time.sleep(1)
        return {"cleanup_seconds": round(time.monotonic() - t0, 2), "pods_remaining": remaining}


RUNNERS: dict[str, type[ScenarioRunner]] = {}


def register_runner(cls: type[ScenarioRunner]) -> type[ScenarioRunner]:
    RUNNERS[cls.TYPE] = cls
    return cls
