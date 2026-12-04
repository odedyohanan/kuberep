# Scheduling stack comparison

- switch strategy: `in-place`
- identical workload inputs: **True** (checksum `8a17effc55530b85...`)

| metric | default | volcano | kueue | provenance |
|---|---|---|---|---|
| jobs_submitted | 16 | 16 | 16 | measured |
| jobs_started | 16 | 16 | 16 | measured |
| jobs_completed | 16 | 16 | 16 | simulated |
| jobs_pending_at_end | 0 | 0 | 0 | measured |
| partial_placements_at_end | 0 | 0 | 0 | measured |
| queue_wait_s | p50 26.6784 / p95 100.7048 / max 100.7048 (n=16) | p50 17.6426 / p95 112.9613 / max 112.9613 (n=16) | p50 13.454 / p95 102.9901 / max 102.9901 (n=16) | measured |
| admission_wait_s | n/a | n/a | p50 0.0192 / p95 102.9151 / max 102.9151 (n=16) | measured,unavailable |
| pod_scheduling_latency_s | p50 44.6075 / p95 97.5484 / max 100.684 (n=51) | p50 1.029 / p95 79.0763 / max 79.0785 (n=51) | p50 0.0052 / p95 10.1858 / max 15.3198 (n=51) | measured |
| placement_span_s | 109.9581 | 119.9731 | 109.9972 | measured |
| makespan_s | 132.5054 | 160.1143 | 149.3362 | simulated |
| nodes_used | 4 | 4 | 4 | measured |
| gpu_allocation_ratio_peak | n/a | n/a | n/a |  |
| gpu_fragmentation_at_peak | n/a | n/a | n/a |  |
| gpu_stranded_at_peak | n/a | n/a | n/a |  |

## Semantic differences between stacks

### default
- No gang scheduling: pods of a multi-pod job are scheduled independently (partial placement possible).
- No queueing: every job is created immediately at its arrival time; pending pods wait in the scheduler's internal queue.
- Admission time is not applicable; queue wait == pod scheduling wait.

### volcano
- Gang scheduling: a job's pods are bound only when minAvailable of them fit at once (minAvailable = canonical min_available; 1 when the input has no gang requirement).
- Queueing: jobs wait as PodGroups (Pending -> Inqueue) in a Volcano Queue; the enqueue action is a job-level resource gate, but it exposes no timestamp, so admission_wait is reported unavailable.
- Pods are created by the Volcano Job controller and bound by volcano-scheduler in periodic sessions (schedule period 1 s), not by kube-scheduler's per-pod loop.
- Priority comes from the PriorityClass on the job/pod group; within-queue order uses Volcano's priority + gang + DRF plugins, not kube-scheduler's queue sort.
- No preemption: the installed scheduler config runs enqueue/allocate/backfill only (no preempt/reclaim action), so high-priority jobs wait instead of evicting; the default/Kueue stacks' 'replace disrupted pods' policy therefore never triggers here.

### kueue
- Admission, not scheduling: Kueue admits a whole job when ClusterQueue quota (sum of the virtual pools' advertised capacity, per ResourceFlavor) is available; kube-scheduler then binds the pods.
- Quota is all-or-nothing per job, but this is NOT gang scheduling: admitted pods may still be placed partially if no node fits (waitForPodsReady is disabled, upstream default).
- Flavors: one ResourceFlavor per virtual pool; Kueue picks the first flavor with free quota and pins the job's pods to that pool via nodeSelector, so all pods of a job land in one pool.
- Quota is aggregate per pool (advertised capacity minus DaemonSet requests on those nodes): it ignores per-node fragmentation, so an admitted job can still have pods Pending until nodes free up.
- Jobs are created suspended; the job controller creates pods only after admission, so queue wait includes admission wait. Admission time = first client-side observation of the Workload's Admitted condition (falls back to its 1 s-resolution lastTransitionTime).
- Pending demand: a job waiting for admission is a suspended Job with NO pods, so pod-level pending counts (unschedulable reasons, stranded GPUs vs pending pods) see zero demand from it; use the per-job pending/admission metrics for cross-stack comparisons.
- Priority: Workload priority comes from the pod PriorityClass and orders the queue; preemption is disabled (ClusterQueue default withinClusterQueue: Never). Like the default stack, pods disrupted by kube-scheduler preemption (DisruptionTarget) are replaced, not counted as Job failures.

Metric definitions are identical across stacks (see docs/architecture/metrics.md). Different outcomes reflect different semantics (gang scheduling, admission, queueing) and are expected; they are not ranked.
