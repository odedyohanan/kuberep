# Profile: gpu-scheduling

**Purpose.** GPU placement, fragmentation and queueing experiments on a heterogeneous *virtual* GPU
fleet - no physical GPU is needed or used.

> GPUs here are **advertised extended resources** (`nvidia.com/gpu` in KWOK node capacity). Nothing
> executes on them: there is no device plugin, no GPU driver, no MIG/sharing/topology awareness.
> Every GPU number KubeREP reports is an **allocation derived from pod requests**, never utilization.

**Status:** experimental since 2026-12-21: no real use yet (see [support levels](README.md)).
Validated once on macOS arm64, Docker VM 8 CPU / 16 GB, kind v0.33.0, Kubernetes v1.37.0.

## Components

| layer | what runs |
|---|---|
| cluster | kind, single schedulable control-plane node (all controllers run here) |
| virtual nodes | in-cluster KWOK v0.8.0; topology `heterogeneous-gpu` |
| stacks | `default`, `volcano` (v1.16.1), `kueue` (v0.21.0), optional `kai` (NVIDIA KAI Scheduler v0.19.1) |

Topology `heterogeneous-gpu` (override with `-t POOL.FIELD=VALUE`):

| pool | nodes | per node | GPU model label |
|---|---|---|---|
| gpu-small | 4 | 16 CPU, 64 Gi, 2 GPUs | T4 (zone-a) |
| gpu-medium | 2 | 32 CPU, 128 Gi, 4 GPUs | A10 (zone-a) |
| gpu-large | 2 | 96 CPU, 1 Ti, 8 GPUs | H100 (zone-b) |
| cpu | 2 | 32 CPU, 128 Gi | - |

Total advertised: 32 GPUs. Kueue gets one ResourceFlavor per pool (i.e. per GPU model), ordered
cpu → gpu-small → gpu-medium → gpu-large; the ClusterQueue quota per flavor equals the pool's advertised
capacity minus DaemonSet requests on those nodes.

## Configuration

```bash
kuberep up gpu-scheduling --name gpu
kuberep up gpu-scheduling --name gpu -t gpu-large.count=4 -t gpu-small.gpus=4
kuberep stack select kueue -e gpu
```

## Measured resource footprint

`docker stats --no-stream` of the kind node container during the runs below:
default stack ~0.62-0.73 GiB; Volcano installed ~0.90-0.94 GiB; Kueue installed ~0.95 GiB;
`up` ≈ 47 s; KAI installed ~1.15-1.25 GiB.

## Scenarios

`mixed-gpu-jobs` (1/2/4/8-GPU pods, 2-pod gangs for 4- and 8-GPU classes, two bursts),
`gpu-fragmentation` (many 1-GPU jobs then 8-GPU jobs), `batch-burst`.

## Example and measured results (Acceptance E)

```bash
kuberep up gpu-scheduling --name gpu
kuberep compare -e gpu --stacks default,volcano,kueue -s mixed-gpu-jobs --seed 42 -p stall_s=120
kuberep down -e gpu -y
```

20 jobs / 25 pods / 68 GPUs requested in two bursts against 32 advertised GPUs; identical workload
checksum `d24fee4b726f…` for all stacks; all runs succeeded with every job completed (simulated):

| metric | default | volcano | kueue | provenance |
|---|---|---|---|---|
| queue_wait_s p50 / p95 / max | 0.01 / 41.6 / 95.9 | 1.67 / 58.7 / 113.1 | 0.06 / 40.8 / 97.6 | measured |
| admission_wait_s p50 / p95 | n/a | n/a | 0.02 / 40.8 | measured |
| pod_scheduling_latency_s p50 / p95 | 0.007 / 90.7 | 1.02 / 45.4 | 0.003 / 0.004 | measured |
| placement_span_s | 106.2 | 123.4 | 108.0 | measured |
| makespan_s | 149.7 | 169.9 | 155.9 | simulated |
| nodes_used | 8 | 5 | 8 | measured |
| placement by pool (pods) | large 14, medium 7, small 4 | large 16, medium 8, small 1 | small 9, medium 4, large 12 | measured |
| gpu_allocation_ratio_peak | 0.875 | 0.75 | 1.0 | derived |
| gpu_fragmentation_at_peak | 1.0 | 0.0 | 0.0 | derived |
| gpu_stranded_at_peak | 4 | 8 | 0 | derived |
| gpu allocated at peak (H100 / A10 / T4) | 16 / 7 / 5 | 16 / 8 / 0 | 16 / 8 / 8 | derived |

Reading it:
* **default** spreads pods by kube-scheduler scoring; at its peak every free GPU sat on a partially used
  node (fragmentation 1.0) and 4 GPUs were stranded below the smallest pending request; wide 8-GPU pods
  waited as Pending pods (pod latency p95 91 s).
* **volcano** (binpack plugin, gang via `minAvailable`) packs onto the large/medium nodes (5 nodes used,
  T4 nodes nearly unused); gang jobs wait as a whole, the 1 s session period sets a ~1 s latency floor.
* **kueue** keeps jobs suspended until a flavor (pool) has quota, so pods are only created when they fit:
  pod scheduling latency stays in milliseconds and all waiting is admission wait. Flavor order sends
  small GPU jobs to T4 nodes first, reaching 100 % allocation at peak. Note that pending demand under
  Kueue is suspended jobs *without pods*, so pod-level "stranded vs pending" numbers are not like-for-like
  with the other stacks (see [scheduling-stacks.md](../scheduling-stacks.md)).

A first run of the same command with the scenario's default `stall_s=30` stopped observing while the
last 2-pod 8-GPU job (30-60 s simulated duration) was still running on Volcano and Kueue
(`jobs_completed 19`), a runner artifact; hence `-p stall_s=120` above (reported in the evidence file).

## NVIDIA KAI Scheduler (optional stack `kai`)

Integrated as an optional stack after Volcano/Kueue worked (`kuberep stack select kai`). Install:
pinned OCI chart 0.19.1 (operator → scheduler, binder, pod-grouper, podgroup/queue controllers, admission;
~40 s incl. functional check); kind node container ~1.15-1.25 GiB with KAI installed.

Validated on this host:
* KAI places pods requesting `nvidia.com/gpu` on KWOK nodes with **static** GPU capacity - no
  fake-gpu-operator needed (functional check: 2-pod 1-GPU Job bound in 2.2 s).
* `compare --stacks kai,default -s mixed-gpu-jobs --seed 42 -p stall_s=120`: all 25 pods placed;
  `gpu_allocation_ratio_peak 1.0`, fragmentation 0.0, stranded 0 (default: 0.875 / 1.0 / 4);
  `queue_wait_s` p50 0.80 s / p95 40.6 s; placement_span 154.7 s vs 110.3 s default.
* In-place kai→default switch: contamination check clean (CRD groups `scheduling.run.ai`, `kai.scheduler`,
  webhooks and namespaces `kai-scheduler`, `kai-resource-reservation` removed).

Caveat: KAI **consolidation** evicts running pods and re-places them (6 `Evict ... resource consolidation`
events in a repro run). In the comparison run 3/20 jobs were not observed completing (pods evicted while
Running stay "Running" in the current pod observer, which ignores deletions - review item K-ARCH-06); a
repeat run completed 20/20. Treat KAI completion/makespan numbers as unreliable until the observer tracks
deletions; placement and GPU allocation numbers are valid.

## Metrics

`gpu_capacity` (simulated), `gpu_allocated_peak`, `gpu_allocation_ratio_peak`, `gpu_fragmentation_at_peak`,
`gpu_stranded_at_peak`, `gpu_fragmentation_mean_while_pending`, `gpu_allocation_by_model_peak` (all
**derived** from 1 s snapshots of bound, unfinished pods vs advertised capacity), plus the scheduling
metrics of [batch-scheduling](batch-scheduling.md). Metric definitions are in
`src/kuberep/observe/scheduling.py`.

## Validation status

Executed on this host (see `docs/engineering/evidence/agent-d-scheduling.md`): `up gpu-scheduling`,
`compare --stacks default,volcano,kueue -s mixed-gpu-jobs` (twice, second with `stall_s=120`), in-place
switches default→volcano→kueue→default→volcano→kueue→default→kai→default with clean contamination
checks, KAI as described above. Not validated: `gpu-fragmentation` and `batch-burst` scenarios, Linux hosts, larger fleets.

## Limitations

* Simulated GPU capacity only (see top). No GPU execution, sharing, MIG, NVLink/topology awareness.
* Pod completion is simulated by KWOK from declared durations.
* Kubernetes 1.37 is outside Volcano's published support matrix (worked in these runs).
* Kueue quota is per pool and blind to per-node fragmentation; Kueue's flavor choice pins all pods of a
  job to one pool.
* kindnet/kube-proxy DaemonSet pods also run on virtual GPU nodes (100m CPU / 50 Mi each).
