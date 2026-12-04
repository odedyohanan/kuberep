# Metrics and provenance

Every number KubeREP reports is a `Metric` (`src/kuberep/observe/metrics.py`) that states where it
came from. This page defines the metric model, the clock, how pods are observed, every metric each
runner emits, and the caveats that apply when stacks are compared. Background:
[ADR 0004](../adr/0004-metric-provenance.md).

## Metric model

| field | meaning |
|---|---|
| `name` | stable identifier (the names in the tables below) |
| `value` | number, mapping, list, or `None` |
| `unit` | e.g. `s`, `ms`, `gpus`, `req/s`; empty for ratios and counts without a unit |
| `provenance` | one of the five values below |
| `source` | what produced the value (e.g. `client watch (pod created -> bound)`) |
| `description` | definition, where it is not obvious from the name |
| `samples` | number of samples behind a distribution or percentile |
| `reason` | why the value is unavailable, or a caveat (e.g. censoring) |

| provenance | meaning |
|---|---|
| `measured` | observed from a real system: API objects, client-side watch, real requests |
| `derived` | computed from measured values or from declared requests vs advertised capacity. Not utilization |
| `simulated` | produced by a simulator, e.g. KWOK stage delays drive pod completion |
| `estimated` | model-based approximation. Defined, but no built-in metric uses it today |
| `unavailable` | not observable here; `value` is `None` and `reason` explains why |

`unavailable(name, reason, unit)` builds an unavailable metric. Where a value is expected but
cannot be observed, runners emit it this way instead of leaving the name out, so the gap is visible
in `metrics.json` and in `report.md` (rendered as `n/a (<reason>)`).

**Distributions.** `distribution(values)` returns
`{count, min, p50, p95, p99, max, mean}`, rounded to 4 decimals, ignoring `None`. Percentiles use
the nearest-rank method without interpolation (the smallest value at or above p% of the samples).
An empty input gives `count: 0` and `None` elsewhere. `metrics.csv` flattens distributions into one
row per key (`queue_wait_s.p50`, ...).

## Clock domain

`src/kuberep/observe/clock.py` defines one client clock for all observations in a process:

```
now() = WALL_ANCHOR + (time.monotonic() - MONO_ANCHOR)
```

Values are epoch-like seconds that cannot jump if NTP adjusts the wall clock during a run. The
anchor (`wall_anchor`, `mono_anchor`) is recorded in every result under `inputs.clock`, so client
timestamps can be related to wall time and to server timestamps. Server timestamps
(`creationTimestamp`, condition `lastTransitionTime`) have 1 s resolution and are kept only for
cross-checking.

Exceptions, documented where they occur: the resilience runner relates the host clock to fortio
access-log timestamps from the load generator's node clock (see
[resilience metrics](#resilience-runner)), and the reconciliation runner parses controller log
timestamps.

## Pod observer

`PodObserver` (`src/kuberep/observe/pods.py`) records, for every pod matching
`kuberep.dev/run=<run id>` in the workload namespace, the client time at which each transition was
first seen:

| field | first seen when |
|---|---|
| `seen_created` | the pod first appears |
| `seen_bound` | `spec.nodeName` is set (also stores `node`) |
| `seen_running` | phase `Running` |
| `seen_finished` | phase `Succeeded` or `Failed` |
| `seen_deleted` | a `DELETED` event, or the pod is missing from the final list |

It also keeps `requests` (container resource requests), `phase`, `server_created`,
`server_scheduled` (`PodScheduled` `lastTransitionTime`), `unschedulable_reason` (message of a
`PodScheduled=False` condition, truncated to 300 characters) and `disruption_reason`.

How it works:

1. `start()` does an initial LIST and returns only after it, so no submission can race the
   observer. Then it watches from the LIST's resourceVersion (`timeout_seconds=5`, bookmarks
   enabled), resuming from the last resourceVersion after each watch timeout.
2. On `410 Gone`, any other API error or exception, it re-LISTs (after 1 s for errors). Errors are
   kept in `errors`; re-LISTs after the first are counted in `relists`. The batch runner turns both
   into a semantic note.
3. A pod first seen through a LIST (initial list, relist after a gap, or the final pass) gets
   `observed_via="list"`: its transition times are when the LIST returned, not when the transition
   happened. Such pods are excluded from `pod_scheduling_latency_s` and counted in its `reason`.
4. `stop()` joins the thread and does a final LIST so late transitions are not lost; pods that
   vanished without a `DELETED` event get `seen_deleted`. Deleted pods stay in the record set.
5. **Preemption.** A pod with condition `DisruptionTarget=True` gets `disruption_reason` (the
   condition reason, e.g. `PreemptionByScheduler`) and `preempted=True`. Preempted pods count in
   `pods_preempted`, but not toward a job's start, its failure, or `placement_by_pool`. The default
   stack's Jobs use a `podFailurePolicy` that ignores `DisruptionTarget`, so preempted pods are
   replaced instead of failing the Job.

`active` means bound and neither finished nor deleted: the pod holds its requested resources.

The batch runner also takes a snapshot of all records every 1 s (plus one at the end) for the GPU
metrics; the snapshots are persisted as `samples.jsonl` so derived metrics can be recomputed.

## Scheduling metrics (batch runner)

Computed by `compute()` in `src/kuberep/observe/scheduling.py` with the same code for every stack.
Times are client clock (above).

Definitions per job:

| term | definition |
|---|---|
| submit | client time just before the job's create request was sent |
| admitted | stack admission time from `job_times()`, only for stacks with an admission layer |
| job_start | time the job first had all `replicas` pods bound (non-preempted pods only) |
| job_done | time the `replicas`-th pod was seen `Succeeded` |
| queue wait | job_start - submit. Includes admission, queueing, scheduling and gang waiting |
| completion | job_done - submit |

**Censoring.** A job that never started has no queue wait, and one that never finished has no
completion time. For `queue_wait_s`, `admission_wait_s` and `job_completion_s` the distribution
covers jobs with a value and adds `censored` (number of submitted jobs without one). When
`censored > 0` it also adds `lower_bound` (`p50`, `p95`, `max`, `mean`), computed with
end-of-observation minus submit for the censored jobs. A stack that leaves the hardest jobs pending
therefore cannot look faster: compare `lower_bound` whenever `censored` is non-zero.

| metric | unit | provenance | definition | unavailable / caveats |
|---|---|---|---|---|
| `jobs_submitted` | | measured | jobs whose create request succeeded | |
| `jobs_started` | | measured | jobs whose replicas were all bound at some point | |
| `jobs_completed` | | simulated on `target=virtual`, else measured | jobs with status `completed` | |
| `jobs_failed` | | measured | jobs with status `failed` | |
| `jobs_pending_at_end` | | measured | submitted jobs never fully placed (status `pending` or `partial`) | counted per canonical job, so suspended Kueue jobs without pods count |
| `jobs_not_submitted` | | measured | workload jobs never submitted (run stopped, timed out or create failed) | |
| `partial_placements_at_end` | | measured | jobs with some but not all pods bound | gang indicator |
| `pods_preempted` | pods | measured | pods with a `DisruptionTarget` condition | |
| `queue_wait_s` | s | measured | distribution of queue wait over submitted jobs | censored + `lower_bound` |
| `pod_scheduling_latency_s` | s | measured | distribution of `seen_bound - seen_created` over watch-observed pods | pods first seen via LIST excluded; `reason` gives their count |
| `admission_wait_s` | s | measured | distribution of admitted - submit | `unavailable` ("stack has no admission layer") when the stack's `LAYERS["admission"]` is empty; censored + `lower_bound` otherwise |
| `job_completion_s` | s | simulated on `target=virtual`, else measured | distribution of completion | censored + `lower_bound`. Simulated value = queue wait + declared duration + KWOK controller processing |
| `placement_span_s` | s | measured | first submit -> last job fully placed | `unavailable` if no job was placed ("no job was placed") |
| `makespan_s` | s | simulated or measured, like `jobs_completed` | first submit -> last job done | `unavailable` unless every workload job completed ("not all jobs completed") |
| `placement_by_pool` | pods | measured | `{pool: bound non-preempted pods}` | |
| `nodes_used` | nodes | measured | distinct nodes any run pod was bound to | |
| `unschedulable_reasons` | | measured | top 5 `PodScheduled=False` messages (120 characters) of unbound pods, with counts | |
| `submission_lag_s` | s | measured | distribution of actual send - planned arrival | arrival schedule fidelity; large values mean the schedule was not honoured |

### GPU metrics

GPU metrics are **derived from pod requests vs advertised node capacity**. They are never
utilization: virtual GPUs execute nothing. They use the 1 s snapshots and consider only nodes with
GPU capacity (`nodes.json`) and active pods on them.

**Fragmentation against a reference request.** At each snapshot the reference request R is the
smallest pending GPU pod request (ordered by GPUs, then CPU, then memory), where pending demand is
every missing pod of a GPU job submitted by then and not fully bound. If nothing GPU is pending,
R is the smallest GPU request in the workload. Then:

```
free(node)     = advertised GPUs - GPUs requested by active pods on the node
usable(node)   = free(node) >= R.gpus
                 AND allocatable cpu - requested cpu >= R.cpu
                 AND allocatable memory - requested memory >= R.memory
stranded       = sum of free(node) over nodes with free(node) > 0 that are not usable
fragmentation  = stranded / sum of free(node)        (0 when nothing is free)
```

The *peak* snapshot is the first one with the most GPUs allocated.

| metric | unit | provenance | definition |
|---|---|---|---|
| `gpu_capacity` | gpus | simulated | total advertised GPUs on GPU nodes |
| `gpu_allocated_peak` | gpus | derived | GPUs requested by active pods at the peak snapshot |
| `gpu_allocation_ratio_peak` | | derived | `gpu_allocated_peak / gpu_capacity` |
| `gpu_fragmentation_at_peak` | | derived | fragmentation at the peak snapshot |
| `gpu_fragmentation_mean_while_pending` | | derived | fragmentation averaged over time, weighting each snapshot by the interval since the previous one, counting only snapshots with pending GPU demand. `unavailable` if no GPU demand was pending ("no GPU demand was pending during sampling") |
| `gpu_stranded_at_peak` | gpus | derived | stranded GPUs at the peak; `samples` = pending GPU pod requests at that snapshot |
| `gpu_allocation_by_model_peak` | | derived | `{gpu_model: {capacity, allocated}}` at the peak (`unknown` if the pool sets no `gpu_model`) |

All seven are `unavailable` with reason "no GPU capacity in topology" when no node advertises GPUs,
or "no snapshots were collected" when there are no snapshots.

## Job statuses and outcome statuses

Per-job status in `jobs.csv` (first match wins):

| status | condition |
|---|---|
| `not-submitted` | the create request was never sent or failed |
| `completed` | `replicas` pods seen `Succeeded` |
| `failed` | a non-preempted pod is `Failed` |
| `running` | all replicas bound at some point (job_start exists) |
| `partial` | some but not all non-preempted pods bound |
| `pending` | submitted, no pod bound |

Batch outcome (`src/kuberep/scenarios/batch.py`). The runner submits each job at
`arrival_s * time_scale`, then waits until every job is done: completed (`complete_on: completed`,
default) or placed (`complete_on: placed`), or failed. A job that could not be submitted counts as
done and is reported separately.

| status | when |
|---|---|
| `succeeded` | every job reached `complete_on`, or a stall happened and the scenario sets `stall_ok: true` (a semantic note records it) |
| `incomplete` | nothing changed for `stall_s` seconds (default 30) with jobs still not done. Running pods due to finish (bound/running time + declared duration + 10 s grace) count as progress |
| `failed` | at least one job failed (non-preemption pod failure), or at least one job could not be submitted, or the runner raised an error |
| `timeout` | the scenario `timeout` (or `--timeout`) elapsed during submission or observation |

Other runners: `network` and `resilience` return `succeeded`, or `failed` when the load generator
completed zero requests; their wait timeouts raise `ExperimentTimeout`, which ends the run as
`timeout`. `reconciliation` returns `timeout` when the scenario timeout is reached before a step, and
`failed` when a step fails.

Result status (`ExperimentResult.status`, `src/kuberep/results.py`) is the runner's status, or
`failed` if the runner raised, or `interrupted` on Ctrl-C / SIGTERM. Only `succeeded` counts as ok:
`kuberep run` exits 1 otherwise (130 when interrupted), and `result.assert_success()` raises.
`metrics.json` and `report.md` are written for every status; if the runner raised, they contain
only collector metrics.

## Comparisons

`kuberep compare` / `Lab.compare` run the same seeded scenario per stack and build a table of
`KEY_METRICS` from `src/kuberep/compare.py`. Inputs are marked not comparable (with a `WARNING`
line in `comparison.md` and `inputs_comparable: false` in `comparison.json`) when workload
checksums, `inputs_fingerprint` (the effective configuration apart from the stack) or seeds differ,
or when any run did not succeed ("numbers are partial").

Caveats printed next to the numbers (`METRIC_CAVEATS`):

| metric | caveat |
|---|---|
| `queue_wait_s` | submit -> all replicas bound. Includes admission (Kueue), gang waiting (Volcano) and scheduler queueing (all). `censored` = jobs never started; compare `lower_bound` when non-zero |
| `admission_wait_s` | only defined for stacks with an admission layer (Kueue); n/a elsewhere by design |
| `pod_scheduling_latency_s` | pod creation -> bind. Under Kueue pods exist only after admission and under Volcano only after the job controller creates them, so this excludes queueing |
| `partial_placements_at_end` | gang schedulers (Volcano with minAvailable) should show 0; the default stack may place jobs partially |
| `gpu_fragmentation_at_peak` | derived from requests vs advertised capacity against the smallest pending GPU request; pending demand is counted per job, so suspended Kueue jobs count |

The comparison also lists each stack's `SEMANTICS`. Different outcomes are expected from stacks with
different semantics; the report does not rank them.

## Metrics by runner

Every run also gets collector metrics: `nodes_total` (node-inventory, always) and
`kubernetes_events` (kubernetes-events, when selected). A collector metric is dropped when the
runner already emitted that name.

### Batch runner

`jobs_submitted`, `jobs_started`, `jobs_completed`, `jobs_failed`, `jobs_pending_at_end`,
`jobs_not_submitted`, `partial_placements_at_end`, `pods_preempted`, `queue_wait_s`,
`pod_scheduling_latency_s`, `admission_wait_s`, `job_completion_s`, `placement_span_s`,
`makespan_s`, `placement_by_pool`, `nodes_used`, `unschedulable_reasons`, `gpu_capacity`,
`gpu_allocated_peak`, `gpu_allocation_ratio_peak`, `gpu_fragmentation_at_peak`,
`gpu_fragmentation_mean_while_pending`, `gpu_stranded_at_peak`, `gpu_allocation_by_model_peak`,
`submission_lag_s`. Definitions are above.

### Network runner

From the fortio load result (`src/kuberep/scenarios/network.py`). Latency percentiles are fortio
histogram estimates (interpolated within buckets) over all requests, including errors.

| metric | unit | provenance | definition |
|---|---|---|---|
| `request_rate_actual_rps` | req/s | measured | fortio `ActualQPS` |
| `requests_total` | requests | measured | requests completed |
| `requests_successful` | requests | measured | HTTP 2xx |
| `requests_failed` | requests | measured | non-2xx and socket errors (code -1) |
| `error_codes` | count by code | measured | `{code: count}` of non-2xx codes |
| `success_ratio` | ratio | derived | successful / total (`None` if no requests) |
| `latency_p50_ms`, `latency_p90_ms`, `latency_p95_ms`, `latency_p99_ms`, `latency_p999_ms` | ms | measured | fortio percentiles; `unavailable` if fortio did not report one |
| `latency_min_ms`, `latency_mean_ms`, `latency_max_ms` | ms | measured | fortio histogram min/avg/max (omitted when there are no requests) |
| `throughput_success_rps` | req/s | derived | successful / actual duration |
| `throughput_response_bytes_per_s` | B/s | derived | response bytes / actual duration |
| `throughput_request_bytes_per_s` | B/s | derived | payload x requests / actual duration (only with `payload_bytes`) |
| `load_duration_s` | s | measured | fortio actual duration |
| `call_graph_services` | services | measured | services in the call graph |
| `hops_cross_node` | hops | measured | hops whose ends are on different nodes |
| `hops_same_node` | hops | measured | hops on one node |
| `services_ready_s` | s | measured | apply -> all call-graph Deployments available with endpoints (0.5 s poll) |
| `kubernetes_events` | events | measured | events in the workload namespace (emitted by the runner itself) |

With latency injection (`inject_delay_ms > 0`, scenario `latency-injection`) the unprefixed metrics
come from the injected run, and the run also emits:

| metric | unit | provenance | definition |
|---|---|---|---|
| `baseline_<fortio metric>` | as above | as above | every fortio metric above (`request_rate_actual_rps` ... `load_duration_s`) for the run before injection, e.g. `baseline_latency_p50_ms` |
| `latency_delta_p50_ms`, `latency_delta_p90_ms`, `latency_delta_p99_ms` | ms | derived | injected minus baseline percentile |
| `chaos_injected_after_s` | s | measured | until the NetworkChaos `AllInjected` condition was seen (1 s poll) |

### Resilience runner

All network-runner metrics (without the latency-injection extras), plus fault metrics computed from the
fortio per-request access log (`src/kuberep/scenarios/resilience.py`). The fault is issued from
the host; on kind/hybrid the load generator node's clock offset is measured with
`docker exec <node> date` and the fault time is shifted into that clock. The offset and its
uncertainty are stated in each derived metric's description and in `fault.json`.

| metric | unit | provenance | definition / unavailable |
|---|---|---|---|
| `fault_at_s` | s | measured | fault time relative to the first request |
| `requests_failed_after_fault` | requests | measured | failed requests starting at or after the fault |
| `error_codes_after_fault` | count by code | measured | `{code: count}` after the fault |
| `error_window_s` | s | measured | last failed minus first failed request start after the fault (0 for a single failure) |
| `first_error_s` | s | derived | fault -> first failed request. `unavailable` with no failures |
| `time_to_first_success_s` | s | derived | fault -> first success after the first failure |
| `recovery_time_s` | s | derived | fault -> start of the final all-success streak, which must last at least `steady_window_s`. 0 if no request failed; `unavailable` if not recovered before the load ended |
| `endpoints_empty_after_s` | s | measured / unavailable | fault -> target Service had no endpoints (100 ms poll, host clock) |
| `endpoints_restored_after_s` | s | measured / unavailable | fault -> endpoints back after being empty |
| `replacement_ready_after_s` | s | measured / unavailable | fault -> a non-victim target pod Ready |
| `baseline_latency_p50_ms`, `baseline_latency_p99_ms` | ms | derived | nearest-rank percentiles of successful requests before the fault |
| `post_recovery_latency_p50_ms`, `post_recovery_latency_p99_ms` | ms | derived | same, after recovery. `unavailable` with no successful requests in the window |

### Reconciliation runner

From `src/kuberep/scenarios/reconciliation.py`. Step latencies are measured from the API write
returning until all expectations hold, by client-side polling (resolution = poll interval + one API
round trip). Distribution metrics without a passed step of that kind are `unavailable` ("no passed
step of this kind in the executed suite").

| metric | unit | provenance | definition |
|---|---|---|---|
| `reconcile_latency_s` | s | measured | create and patch steps of the object under test -> expected state observed |
| `create_convergence_s` | s | measured | create -> desired state |
| `update_convergence_s` | s | measured | spec change -> desired state |
| `self_heal_s` | s | measured | dependent deleted or tampered -> restored |
| `error_report_latency_s` | s | measured | invalid spec (failure-injection step) -> error reported in status |
| `garbage_collection_s` | s | measured | object deleted -> dependents gone |
| `controller_recovery_s` | s | measured | controller pods deleted / scaled up -> new pod available (100 ms poll) |
| `catch_up_convergence_s` | s | measured | controller started after missed changes -> desired state |
| `steps_passed` | | measured | passed steps |
| `steps_total` | | measured | steps in the suite |
| `controller_container_restarts` | | measured | restartCount of current controller pods (crash restarts); only if the component declares `controller.deployment` |
| `reconcile_count` | | measured | controller log lines matching `controller.reconcile_log_pattern` during the run; `unavailable` without a pattern |
| `reconcile_error_count` | | measured | lines matching `controller.error_log_pattern` (only if declared) |
| `controller_reconcile_duration_s` | s | measured | distribution of the pattern's `duration_ms` group (only if present in the logs) |
