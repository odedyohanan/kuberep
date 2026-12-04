"""Volcano stack: Volcano Queue + volcano-scheduler + Volcano Job controller.

Rendering: one canonical ``Job`` -> one ``batch.volcano.sh/v1alpha1`` Job with a single task.
  * ``schedulerName: volcano`` (job and pod template)
  * ``minAvailable`` = canonical ``min_available`` (gang size). When the canonical job has no gang
    requirement we set ``minAvailable: 1`` explicitly - otherwise Volcano's mutating webhook would
    default it to the total replica count and silently *add* gang semantics the input did not ask for.
  * ``queue`` = the KubeREP-owned Queue created by ``setup()`` for this run.

Queue decision: every run gets its own cluster-scoped Volcano ``Queue`` named
``kuberep-<hash(run id)>``, labelled ``kuberep.dev/owned-by=kuberep`` and ``kuberep.dev/run=<id>``,
with no ``capability`` limit (so it may use the whole cluster, like the default stack). Using a fresh
queue instead of Volcano's shared ``default`` queue keeps queue status/accounting from one run out of
the next and lets teardown delete exactly what setup created (label-selected).
"""

from __future__ import annotations

import hashlib
from typing import Any

from kubernetes.client.rest import ApiException

from ..kube import Kube
from ..safety import OWNED_LABELS, OWNED_SELECTOR, RUN_LABEL
from ..workloads.model import Job
from . import register
from .base import RenderContext, Rendered, SchedulingStack
from .naming import object_name

VC_GROUP = "batch.volcano.sh"
VC_VERSION = "v1alpha1"
SCHED_GROUP = "scheduling.volcano.sh"
SCHED_VERSION = "v1beta1"
SCHEDULER = "volcano"


def queue_name(run_id: str) -> str:
    return "kuberep-" + hashlib.sha256(run_id.encode()).hexdigest()[:10]


class VolcanoStack(SchedulingStack):
    NAME = "volcano"
    DESCRIPTION = "Volcano Queue + volcano-scheduler (gang via minAvailable) + Volcano Job controller"
    COMPONENTS = ["volcano"]
    SCHEDULER_NAME = SCHEDULER
    LAYERS = {
        "admission": None,
        "queue_manager": "Volcano Queue (one KubeREP-owned queue per run, no capability limit)",
        "pod_scheduler": "volcano-scheduler (actions: enqueue, allocate, backfill)",
        "job_controller": "Volcano Job controller (batch.volcano.sh/v1alpha1)",
    }
    SEMANTICS = [
        "Gang scheduling: a job's pods are bound only when minAvailable of them fit at once "
        "(minAvailable = canonical min_available; 1 when the input has no gang requirement).",
        "Queueing: jobs wait as PodGroups (Pending -> Inqueue) in a Volcano Queue; the enqueue action is a "
        "job-level resource gate, but it exposes no timestamp, so admission_wait is reported unavailable.",
        "Pods are created by the Volcano Job controller and bound by volcano-scheduler in periodic sessions "
        "(schedule period 1 s), not by kube-scheduler's per-pod loop.",
        "Priority comes from the PriorityClass on the job/pod group; within-queue order uses Volcano's "
        "priority + gang + DRF plugins, not kube-scheduler's queue sort.",
        "No preemption: the installed scheduler config runs enqueue/allocate/backfill only (no preempt/"
        "reclaim action), so high-priority jobs wait instead of evicting; the default/Kueue stacks' "
        "'replace disrupted pods' policy therefore never triggers here.",
    ]

    # ------------------------------------------------------------------ stack objects

    def setup(self, kube: Kube, ctx: RenderContext, topology: Any) -> list[dict[str, Any]]:
        name = queue_name(ctx.run_id)
        ctx.queue = name
        q = {
            "apiVersion": f"{SCHED_GROUP}/{SCHED_VERSION}",
            "kind": "Queue",
            "metadata": {"name": name, "labels": {**OWNED_LABELS, RUN_LABEL: ctx.run_id}},
            "spec": {"weight": 1, "reclaimable": True},
        }
        kube.apply_objects([q])
        from .checks import queue_open

        # the webhook rejects jobs for a queue whose status.state is not (yet) Open
        kube.wait_for(f"Volcano queue {name} Open", lambda: queue_open(kube, name), timeout=60, interval=0.5)
        return [q]

    def teardown(self, kube: Kube, ctx: RenderContext) -> None:
        """Delete run-labelled (or, for run_id='*', all KubeREP-owned) vcjobs, then their queues."""
        sel = OWNED_SELECTOR if ctx.run_id == "*" else f"{RUN_LABEL}={ctx.run_id}"
        if not _api_present(kube):
            return
        ns_args = ["-A"] if ctx.run_id == "*" else ["-n", ctx.namespace]
        kube.kubectl("delete", f"jobs.{VC_GROUP}", *ns_args, "-l", sel, "--ignore-not-found",
                     "--wait=true", "--timeout=120s", check=False, timeout=180)
        # PodGroups are owned by the vcjob and garbage-collected; delete leftovers explicitly
        kube.kubectl("delete", f"podgroups.{SCHED_GROUP}", *ns_args, "-l", sel, "--ignore-not-found",
                     "--wait=false", check=False, timeout=120)
        kube.kubectl("delete", f"queues.{SCHED_GROUP}", "-l", sel, "--ignore-not-found",
                     "--wait=true", "--timeout=60s", check=False, timeout=120)

    # ------------------------------------------------------------------ rendering

    def render(self, job: Job, ctx: RenderContext) -> Rendered:
        notes: list[str] = []
        queue = ctx.queue or "default"
        if job.queue and job.queue != queue:
            notes.append(f"{job.id}: queue '{job.queue}' mapped to the run's Volcano queue '{queue}'")
        min_av = job.min_available or 1
        if min_av > job.replicas:
            notes.append(f"{job.id}: min_available={min_av} > replicas={job.replicas}; clamped to replicas")
            min_av = job.replicas
        template = self.pod_template(job, ctx, scheduler_name=SCHEDULER)
        spec: dict[str, Any] = {
            "schedulerName": SCHEDULER,
            "queue": queue,
            "minAvailable": min_av,
            "maxRetry": 0,
            "tasks": [{"name": "work", "replicas": job.replicas, "template": template}],
        }
        pc = template["spec"].get("priorityClassName")
        if pc:
            spec["priorityClassName"] = pc
        obj = {
            "apiVersion": f"{VC_GROUP}/{VC_VERSION}",
            "kind": "Job",
            "metadata": {"name": object_name(self, job, ctx), "namespace": ctx.namespace,
                         "labels": self.labels(job, ctx)},
            "spec": spec,
        }
        return Rendered([obj], notes)


def _api_present(kube: Kube) -> bool:
    try:
        return kube.crd_exists(f"jobs.{VC_GROUP}")
    except ApiException:
        return False


register(VolcanoStack)
