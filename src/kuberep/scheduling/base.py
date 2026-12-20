"""Scheduling stack contract.

A scheduling stack is NOT "a scheduler". It is a composition of layers, any of which may be
absent:

  admission      decides *whether/when* a workload may start (e.g. Kueue)
  queue_manager  orders/holds pending workloads (Kueue ClusterQueue, Volcano Queue)
  pod_scheduler  binds pods to nodes (kube-scheduler, volcano-scheduler)
  job_controller turns a job object into pods (batch/v1 Job controller, Volcano job controller)

Adapters translate the canonical ``Job`` into stack-native objects and must report every
canonical field they cannot honour via ``semantic_notes`` instead of dropping it silently.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any, ClassVar

from ..kube import Kube
from ..safety import OWNED_LABELS, RUN_LABEL
from ..topology import KWOK_TOLERATION, NODE_KIND_LABEL
from ..workloads.model import Job

JOB_LABEL = "kuberep.dev/job"
CLASS_LABEL = "kuberep.dev/class"
KWOK_DELAY_ANNOTATION = "pod-complete.stage.kwok.x-k8s.io/delay"
KWOK_JITTER_ANNOTATION = "pod-complete.stage.kwok.x-k8s.io/jitter-delay"
# Every other KWOK "general" stage defaults to a random 1-5 s delay from KWOK's unseeded RNG.
# Pin them to 0 so simulated occupancy == declared duration (deterministic input).
KWOK_ZERO_DELAY_ANNOTATIONS = {
    f"{stage}.stage.kwok.x-k8s.io/{key}": "0ms"
    for stage in ("pod-create", "pod-ready", "pod-init-container-running", "pod-init-container-completed")
    for key in ("delay", "jitter-delay")
} | {"pod-delete.stage.kwok.x-k8s.io/delay": "0ms"}
# Bare pods have no Job owner, so KWOK's upstream pod-complete stage ignores them. KubeREP's own
# stage (catalog/kwok/pod-complete-bare.yaml) completes them this long after they turn Running.
RUN_DURATION_ANNOTATION = "kuberep.dev/run-duration"
PAUSE_IMAGE = "registry.k8s.io/pause:3.10"
SLEEP_IMAGE = "busybox:1.36"


@dataclass
class RenderContext:
    namespace: str
    run_id: str
    target: str = "virtual"  # virtual -> KWOK nodes (simulated execution); real -> real containers
    queue: str | None = None
    run_suffix: str = ""
    priority_classes: dict[int, str] = field(default_factory=dict)
    extra_labels: dict[str, str] = field(default_factory=dict)


@dataclass
class Rendered:
    objects: list[dict[str, Any]]
    semantic_notes: list[str] = field(default_factory=list)


@dataclass
class JobTimes:
    """Stack-level lifecycle timestamps for one job (epoch seconds, None if not applicable)."""

    admitted: float | None = None  # epoch seconds, client clock when first observed if possible
    admission_source: str | None = None  # e.g. "client watch of Workload" | "server lastTransitionTime (1s)"
    admitted_server: str | None = None  # server timestamp, cross-check only


class SchedulingStack(ABC):
    NAME: ClassVar[str]
    DESCRIPTION: ClassVar[str]
    COMPONENTS: ClassVar[list[str]] = []  # catalog component ids to install
    LAYERS: ClassVar[dict[str, str | None]] = {}
    SEMANTICS: ClassVar[list[str]] = []  # documented differences shown in comparisons
    SCHEDULER_NAME: ClassVar[str] = "default-scheduler"
    POD_OBJECTS: ClassVar[bool] = False  # can render Job.object == "pod" (bare pods)

    def setup(self, kube: Kube, ctx: RenderContext, topology: Any) -> list[dict[str, Any]]:
        """Create stack-level experiment objects (queues, flavors). Returns created objects."""
        return []

    def teardown(self, kube: Kube, ctx: RenderContext) -> None:
        """Delete stack-level experiment objects created by setup()."""

    @abstractmethod
    def render(self, job: Job, ctx: RenderContext) -> Rendered: ...

    def job_times(self, kube: Kube, ctx: RenderContext) -> dict[str, JobTimes]:
        """Per-job admission information, if the stack has an admission layer."""
        return {}

    def describe(self) -> dict[str, Any]:
        return {
            "name": self.NAME,
            "description": self.DESCRIPTION,
            "components": self.COMPONENTS,
            "layers": self.LAYERS,
            "semantics": self.SEMANTICS,
        }

    # ------------------------------------------------------------ shared helpers

    @staticmethod
    def object_name(job: Job, ctx: RenderContext) -> str:
        """Kubernetes object name: canonical job id + run suffix, so runs never collide on names.

        The canonical id is preserved in the ``kuberep.dev/job`` label.
        """
        return f"{job.id}-{ctx.run_suffix}" if ctx.run_suffix else job.id

    @staticmethod
    def labels(job: Job, ctx: RenderContext) -> dict[str, str]:
        return {
            **OWNED_LABELS,
            RUN_LABEL: ctx.run_id,
            JOB_LABEL: job.id,
            CLASS_LABEL: job.workload_class,
            **ctx.extra_labels,
        }

    @staticmethod
    def pod_template(job: Job, ctx: RenderContext, scheduler_name: str = "default-scheduler") -> dict[str, Any]:
        """Pod template shared by adapters. Virtual targets get KWOK delay annotations."""
        requests: dict[str, str] = {"cpu": job.cpu, "memory": job.memory, **job.extended}
        limits: dict[str, str] = {}
        if job.gpus:
            requests[job.gpu_resource] = str(job.gpus)
            limits[job.gpu_resource] = str(job.gpus)  # extended resources require limits == requests
        if job.cpu_limit:
            limits["cpu"] = job.cpu_limit
        if job.memory_limit:
            limits["memory"] = job.memory_limit
        annotations: dict[str, str] = {}
        tolerations: list[dict[str, Any]] = []
        node_selector = dict(job.node_selector)
        if ctx.target == "virtual":
            dur = f"{int(round(job.duration_s * 1000))}ms"
            annotations.update(KWOK_ZERO_DELAY_ANNOTATIONS)
            annotations[KWOK_DELAY_ANNOTATION] = dur
            annotations[KWOK_JITTER_ANNOTATION] = dur  # jitter == delay -> deterministic duration
            if job.usage:
                annotations.update(job.usage.annotations())
            tolerations.append(KWOK_TOLERATION)
            node_selector.setdefault(NODE_KIND_LABEL, "virtual")
            container = {"name": "work", "image": PAUSE_IMAGE}
        else:
            container = {
                "name": "work",
                "image": SLEEP_IMAGE,
                "command": ["sh", "-c", f"sleep {job.duration_s}"],
            }
        container["resources"] = {"requests": requests, **({"limits": limits} if limits else {})}
        spec: dict[str, Any] = {
            "restartPolicy": "Never",
            "schedulerName": scheduler_name,
            "terminationGracePeriodSeconds": 0,
            "containers": [container],
        }
        if tolerations:
            spec["tolerations"] = tolerations
        if node_selector:
            spec["nodeSelector"] = node_selector
        if job.priority is not None and job.priority in ctx.priority_classes:
            spec["priorityClassName"] = ctx.priority_classes[job.priority]
        elif job.priority_class:
            spec["priorityClassName"] = job.priority_class
        return {
            "metadata": {"labels": SchedulingStack.labels(job, ctx), "annotations": annotations},
            "spec": spec,
        }

    @staticmethod
    def bare_pod(job: Job, ctx: RenderContext, scheduler_name: str = "default-scheduler") -> dict[str, Any]:
        """One pod without a job controller (Job.object == "pod")."""
        tpl = SchedulingStack.pod_template(job, ctx, scheduler_name)
        meta = tpl["metadata"]
        if ctx.target == "virtual":
            ann = meta["annotations"]
            dur = ann.pop(KWOK_DELAY_ANNOTATION)
            ann.pop(KWOK_JITTER_ANNOTATION)
            ann[RUN_DURATION_ANNOTATION] = dur
        meta["name"] = SchedulingStack.object_name(job, ctx)
        meta["namespace"] = ctx.namespace
        return {"apiVersion": "v1", "kind": "Pod", "metadata": meta, "spec": tpl["spec"]}
