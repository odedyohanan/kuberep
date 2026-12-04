"""NVIDIA KAI Scheduler stack (optional, GPU-oriented).

Rendering: plain ``batch/v1`` Job whose pods set ``schedulerName: kai-scheduler`` and the label
``kai.scheduler/queue: default-queue``. KAI's pod-grouper creates a PodGroup per Job; kai-scheduler
places pods and the binder binds them.

Queue decision: the run uses KAI's ``default-queue`` (created by the chart, quota 0 / limit -1, i.e. no
limit, over-quota weight 1). KubeREP does not create KAI queues, so ``setup``/``teardown`` are no-ops and
nothing outlives a run except what the workload cleanup removes.
"""

from __future__ import annotations

from ..workloads.model import Job
from . import register
from .base import RenderContext, Rendered, SchedulingStack
from .naming import object_name

SCHEDULER = "kai-scheduler"
QUEUE_LABEL = "kai.scheduler/queue"
DEFAULT_QUEUE = "default-queue"


class KaiStack(SchedulingStack):
    NAME = "kai"
    DESCRIPTION = "NVIDIA KAI Scheduler (default-queue) + batch/v1 Job controller (optional, GPU-oriented)"
    COMPONENTS = ["kai-scheduler"]
    SCHEDULER_NAME = SCHEDULER
    LAYERS = {
        "admission": None,
        "queue_manager": "KAI Queue 'default-queue' (hierarchical queues, no quota limit)",
        "pod_scheduler": "kai-scheduler + binder",
        "job_controller": "batch/v1 Job controller (KAI pod-grouper creates a PodGroup per Job)",
    }
    SEMANTICS = [
        "Pods are scheduled by kai-scheduler (session based, bin-packing by default) and bound by KAI's "
        "binder; kube-scheduler is not involved.",
        "Gang size of batch/v1 Jobs is decided by KAI's pod-grouper; canonical min_available is not mapped.",
        "All jobs share KAI's default-queue (no quota limit); KAI's fairness/over-quota logic applies only "
        "between queues, so it is not exercised by single-queue runs.",
        "GPUs on virtual nodes are static extended resources (no fake-gpu-operator): no GPU sharing or "
        "fractions; allocation figures are derived from requests.",
        "No admission layer: admission_wait is unavailable. Disrupted (preempted) pods are replaced, as on "
        "the default stack (podFailurePolicy ignores DisruptionTarget).",
        "Consolidation: KAI evicts RUNNING pods and re-places them to reduce fragmentation (events 'Evict ... "
        "preempted and rescheduled due to bin packing (resource consolidation)'); with simulated durations the "
        "replacement pod restarts its duration, and pod-level metrics depend on the observer tracking deletions.",
    ]

    def render(self, job: Job, ctx: RenderContext) -> Rendered:
        notes: list[str] = []
        if job.min_available and job.min_available > 1:
            notes.append(f"{job.id}: min_available={job.min_available} not mapped (KAI pod-grouper decides "
                         "the gang size of batch/v1 Jobs)")
        if job.queue and job.queue != DEFAULT_QUEUE:
            notes.append(f"{job.id}: queue '{job.queue}' mapped to KAI '{DEFAULT_QUEUE}'")
        template = self.pod_template(job, ctx, scheduler_name=SCHEDULER)
        template["metadata"]["labels"][QUEUE_LABEL] = DEFAULT_QUEUE
        labels = {**self.labels(job, ctx), QUEUE_LABEL: DEFAULT_QUEUE}
        obj = {
            "apiVersion": "batch/v1",
            "kind": "Job",
            "metadata": {"name": object_name(self, job, ctx), "namespace": ctx.namespace, "labels": labels},
            "spec": {
                "parallelism": job.replicas,
                "completions": job.replicas,
                "backoffLimit": 0,
                "podFailurePolicy": {"rules": [{"action": "Ignore",
                                                "onPodConditions": [{"type": "DisruptionTarget"}]}]},
                "template": template,
            },
        }
        return Rendered([obj], notes)


register(KaiStack)
