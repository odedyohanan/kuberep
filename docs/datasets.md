# Datasets: the `recorder` collector

The `recorder` collector writes a Parquet dataset for each run: what Kubernetes did with the run's
pods, and how full every node was over time. It is meant for analysis and model training (for
example, scheduling research that learns from placements).

## Turning it on

In a profile (usually a project recipe):

```yaml
# .kuberep/profiles/my-fleet.yaml
apiVersion: kuberep.dev/v1alpha1
kind: Profile
metadata: {name: my-fleet}
spec:
  extends: scheduler-large-scale
  topology: {parameters: {fleet.count: 50}}
  add_collectors: [recorder]
```

Or for one run: `Lab.run(..., collectors=["kubernetes-events", "recorder"])`, or
`observability.collectors` in an experiment file.

It needs `pyarrow`: `pip install 'kuberep[datasets]'`. Without it, the run fails before any workload
is submitted.

`KUBEREP_RECORDER_INTERVAL` sets the node sampling interval in seconds (default 5).

## Files

In the run's result directory, under `dataset/`:

| file | one row per | contents |
|---|---|---|
| `pod_lifecycle.parquet` | pod and transition | `created`, `scheduled`, `running`, `finished`, `deleted`, each the first time it was seen |
| `node_state.parquet` | node and sample | allocatable CPU, memory and GPUs; what this run's active pods request on it; pod count; synthetic usage (virtual nodes) |
| `scheduling_decisions.parquet` | pod | chosen node, requests, created, scheduled, running and finished times, pending time, unschedulable reason, preemption |
| `jobs.parquet` | workload job | the workload as submitted: class, arrival, requests, limits, duration, priority, queue, usage profile parameters, and a `source_<key>` column per key of the jobs' `source` |
| `pod_usage.parquet` | running pod and node sample | the synthetic usage model's true CPU (millicores) and memory (MiB) at the pod's age |
| `dataset.yaml` | - | schema version, run id, sample interval, row counts, and a description of every column |

Every row has `run_id`, so datasets from many runs can be concatenated. Join pods to their job with
`job` (the pods' `kuberep.dev/job` label). `jobs.parquet` is written by batch scenarios; other
scenarios leave it empty.

## Usage ground truth

For jobs with usage profiles ([workloads.md](workloads.md)) on virtual nodes, `pod_usage.parquet`
and the `cpu_usage_m` / `mem_usage_mi` columns of `node_state.parquet` hold the usage model's true
value at each node sample. They are computed from the profile at the pod's age (seconds since its
`creationTimestamp`), the same function KWOK evaluates for its gauges, so they do not depend on scrape
timing. A pod counts from `running` until `finished` or `deleted`. On real nodes the columns are empty:
nothing measured them.

## Times

- `t`, `t_created`, `t_scheduled`, ... are seconds since the recorder started, on the client clock
  (millisecond resolution, monotonic). They come from a pod watch, so they include the watch
  delivery delay, which is a few milliseconds locally.
- `t_api` is the API server's own timestamp (epoch seconds, 1-second resolution), for cross-checks.
- A pod first seen in a relist (after a watch gap) has `observed_via: list`. Its times are upper
  bounds, and `pending_s` is left empty.

## Provenance

`pod_lifecycle.parquet` has a `provenance` column on every row:

- `observed`: the API server reported it.
- `synthetic`: KWOK simulated it on a virtual node (`running`, `finished`). No container ran, so
  these times come from the workload's declared duration, not from execution.

In `node_state.parquet`, allocatable values are observed. The requested and pod count columns are
derived from the pod watch. `dataset.yaml` states the provenance of each column.

KWOK nodes never slow down when they are overloaded. Completion times on virtual nodes do not depend
on placement. Measuring that needs real nodes (kind).
