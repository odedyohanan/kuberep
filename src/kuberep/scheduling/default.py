from __future__ import annotations

from ..workloads.model import Job
from .base import RenderContext, Rendered, SchedulingStack


class DefaultStack(SchedulingStack):
    NAME = "default"
    DESCRIPTION = "Upstream kube-scheduler + batch/v1 Job controller, no admission or queueing layer"
    COMPONENTS: list[str] = []
    POD_OBJECTS = True
    LAYERS = {
        "admission": None,
        "queue_manager": None,
        "pod_scheduler": "kube-scheduler",
        "job_controller": "batch/v1 Job controller",
    }
    SEMANTICS = [
        "No gang scheduling: pods of a multi-pod job are scheduled independently (partial placement possible).",
        "No queueing: every job is created immediately at its arrival time; pending pods wait in the "
        "scheduler's internal queue.",
        "Admission time is not applicable; queue wait == pod scheduling wait.",
        "Preempted pods are replaced (podFailurePolicy ignores DisruptionTarget); preemptions are counted.",
    ]

    def render(self, job: Job, ctx: RenderContext) -> Rendered:
        notes = []
        if job.min_available and job.min_available > 1:
            notes.append(f"{job.id}: min_available={job.min_available} ignored (no gang scheduling)")
        if job.queue:
            notes.append(f"{job.id}: queue '{job.queue}' ignored (no queue manager)")
        if job.object == "pod":
            notes.append("bare pods (object 'pod') are not replaced when preempted or evicted")
            return Rendered([self.bare_pod(job, ctx)], notes)
        obj = {
            "apiVersion": "batch/v1",
            "kind": "Job",
            "metadata": {
                "name": self.object_name(job, ctx),
                "namespace": ctx.namespace,
                "labels": self.labels(job, ctx),
            },
            "spec": {
                "parallelism": job.replicas,
                "completions": job.replicas,
                "backoffLimit": 0,
                # Preempted/evicted pods (DisruptionTarget) are replaced instead of failing the Job;
                # any other pod failure fails the Job immediately.
                "podFailurePolicy": {"rules": [{"action": "Ignore", "onPodConditions": [{"type": "DisruptionTarget"}]}]},
                "template": self.pod_template(job, ctx),
            },
        }
        return Rendered([obj], notes)
