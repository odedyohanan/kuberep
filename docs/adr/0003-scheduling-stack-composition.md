# ADR 0003: Scheduling stacks as layered compositions with semantic notes

Status: accepted

Context: Kueue is admission/queueing on top of kube-scheduler; Volcano is a batch scheduler with its
own job controller and gang semantics; the default scheduler has neither. Treating them as
interchangeable "schedulers" would make comparisons misleading.

Decision: `SchedulingStack` declares layers (admission, queue_manager, pod_scheduler,
job_controller), its catalog components and documented SEMANTICS. Adapters render the canonical
`Job` and must report unsupported fields via `semantic_notes`. Metric definitions are identical
across stacks; admission wait is `unavailable` for stacks without an admission layer.
