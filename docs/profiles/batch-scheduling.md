# Profile: batch-scheduling

**Purpose.** Batch admission and placement experiments that compare scheduling *stacks* (default
kube-scheduler, Volcano, Kueue) on an identical virtual topology with an identical seeded workload.

**Status:** partially-validated (macOS arm64, Docker VM 8 CPU / 16 GB, kind v0.33.0, Kubernetes
v1.37.0 node image). See "Validation status".

## Components

| layer | what runs | where |
|---|---|---|
| cluster | kind, single control-plane node (schedulable) | real container |
| virtual nodes | in-cluster KWOK controller v0.8.0 + vendored node stages and "general" pod stages | `kube-system` |
| topology `batch-cluster` | 4 virtual nodes, 8 CPU / 32 Gi each, taint `kwok.x-k8s.io/node=fake:NoSchedule` | KWOK `Node` objects |
| stack `default` | kube-scheduler + batch/v1 Job controller | built in |
| stack `volcano` | Volcano v1.16.1 (Helm chart `volcano` 1.16.1): scheduler, controllers, admission webhooks | `volcano-system` |
| stack `kueue` | Kueue v0.21.0 (release manifests, server-side apply) | `kueue-system` |

Only one of Volcano / Kueue is installed at a time; `stack select` / `compare` switch in place with a
contamination check (see [scheduling-stacks.md](../scheduling-stacks.md)).

## Configuration

```bash
kuberep up batch-scheduling --name batch                 # default stack
kuberep up batch-scheduling -t batch.count=8             # 8 virtual nodes
kuberep stack select volcano -e batch                    # in-place switch (installs + verifies)
kuberep stack select kueue -e batch --strategy recreate  # clean rebuild instead
```

Stack objects are created per run and deleted afterwards (label `kuberep.dev/run=<id>`):
Volcano gets an own `Queue` (no capability limit); Kueue gets one `ResourceFlavor` per pool,
a `ClusterQueue` whose quota equals the pool capacity minus DaemonSet requests on those nodes,
and a `LocalQueue`.

## Measured resource footprint

`docker stats --no-stream` of the single kind node container (8-CPU / 16 GB Docker VM), idle between runs:

| state | memory | CPU (idle) |
|---|---|---|
| default stack (KWOK + 4 virtual nodes) | ~0.62 GiB | ~9-12 % of one core |
| Kueue installed | ~1.0 GiB | ~10 % |
| Volcano installed | see [gpu-scheduling](gpu-scheduling.md) (same node layout) | |

Times (same host): `up` ≈ 46 s; switch default→Volcano ≈ 21 s incl. functional check; Volcano→Kueue
≈ 44 s (uninstall + install + check).

## Scenarios

`batch-burst`, `homogeneous-batch`, `mixed-job-sizes` (gang jobs of 1/4/8 pods), `priority-competition`,
`resource-exhaustion`. All run on virtual nodes (simulated execution; durations come from the KWOK
pod-complete delay).

## Example

```bash
kuberep up batch-scheduling --name batch
kuberep compare -e batch --stacks default,volcano,kueue -s mixed-job-sizes --seed 42
kuberep down -e batch -y
```

Measured result of that command (16 jobs / 51 pods, seed 42, checksum `8a17effc5553…`, in-place switches,
all three runs succeeded; full table in
[`examples/results/compare-mixed-job-sizes`](../../examples/results/compare-mixed-job-sizes/comparison.md)):

| metric | default | volcano | kueue |
|---|---|---|---|
| queue_wait_s p50 / p95 | 26.7 / 100.7 | 17.6 / 113.0 | 13.5 / 103.0 |
| admission_wait_s p50 / p95 | n/a | n/a | 0.02 / 102.9 |
| pod_scheduling_latency_s p50 / p95 | 44.6 / 97.5 | 1.03 / 79.1 | 0.005 / 10.2 |
| placement_span_s | 110.0 | 120.0 | 110.0 |
| makespan_s (simulated) | 132.5 | 160.1 | 149.3 |

How to read it: with the default stack, pods of wide jobs are created immediately and wait as Pending
pods (high pod scheduling latency). Volcano holds the whole gang until
`minAvailable` pods fit (wide jobs wait longer: 80.7 s / 113.0 s queue wait vs 26.7 s / 67.7 s with
default), and schedules in 1 s sessions (latency floor ~1 s). Kueue keeps jobs suspended without pods
until quota is free, so almost all waiting shows up as admission wait and pod scheduling latency is tiny.
These are different semantics, not a ranking.

## Metrics

Per run: `queue_wait_s`, `pod_scheduling_latency_s`, `admission_wait_s` (Kueue only; other stacks
`unavailable`), `placement_span_s`, `makespan_s` / `job_completion_s` (**simulated**),
`partial_placements_at_end`, `jobs_pending_at_end`, `placement_by_pool`, `nodes_used`. Each result also
records `inputs.switch_strategy` and `inputs.switch_check`.

## Validation status

Executed on this host (commands and output in
[`docs/engineering/evidence/agent-d-scheduling.md`](../engineering/evidence/agent-d-scheduling.md)):

* `kuberep up batch-scheduling` → ready, 5 nodes (1 real + 4 virtual).
* Volcano functional check: 2-pod gang Volcano Job bound by volcano-scheduler (~2 s).
* Kueue functional check: Workload admitted and pod bound.
* `mixed-job-sizes` (smoke and full) on all three stacks, `compare --stacks default,volcano,kueue` twice.
* In-place transitions default→volcano→kueue→default→volcano→kueue→default→volcano→kueue, all with
  empty contamination leftovers and a successful pod admissibility probe.

Not validated here: `priority-competition`, `resource-exhaustion`, `batch-burst` on Volcano/Kueue;
`recreate` strategy; Linux/amd64 hosts.

## Limitations

* Workload pods run on KWOK virtual nodes: no container executes; completion times are simulated.
* Kubernetes 1.37 (kind v0.33.0 default) is outside Volcano's published support matrix (≤1.36); it
  worked in these runs.
* Volcano's enqueue gate has no timestamp → no admission wait for Volcano.
* Kueue quota is aggregate per pool and ignores per-node fragmentation (admitted jobs can still have
  Pending pods); Kueue-suspended jobs have no pods, so pod-level pending metrics see no demand from them.
* kindnet/kube-proxy DaemonSet pods also land on virtual nodes (100m CPU / 50 Mi each).
* Stack images are pulled from public registries at install time.
