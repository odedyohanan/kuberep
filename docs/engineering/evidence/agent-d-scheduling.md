# Evidence: Volcano / Kueue stacks, batch-scheduling and gpu-scheduling (Agent D)

Host: macOS arm64, Docker VM 8 CPU / 16 GB (shared with other workloads), kind v0.33.0
(node image `kindest/node:v1.37.0`), kubectl v1.36.3, helm v4.2.3, kwokctl v0.8.0.
Environment: `KUBEREP_HOME=<worktree>/.kuberep`, `KUBEREP_EXTRA_CA_FILE=<pem>` (TLS-intercepting proxy).
Date: 2026-12-04. Paths below are shortened; all commands used the worktree's `.venv/bin/kuberep`.

## 1. batch-scheduling environment

```
$ kuberep -v up batch-scheduling --name batch-d
INFO kuberep.lab: environment batch-d ready in 45.8s
nodes: {total: 5, virtual: 4}   kubernetes_server: v1.37.0
```

Baseline before any stack work: `kuberep run -e batch-d -s mixed-job-sizes --smoke --seed 42` →
`status=succeeded`, 6/6 jobs completed (default stack).

## 2. Volcano install + functional check

First attempt failed honestly: the functional check submitted its Volcano Job before the scheduler had
opened the `default` queue (upstream issue #6306):

```
admission webhook "validatejob.volcano.sh" denied the request: invalid job queue reference:
can only submit workload to queue with state `Open`, queue `default` status is ``;
```

Fix: the check (and `VolcanoStack.setup` for its per-run queue) waits for `status.state == Open`.

```
$ kuberep stack select volcano -e batch-d                 # 20.9 s wall
stack 'volcano' active in 'batch-d' (strategy: in-place)
$ python -c "...components.verify(lab.kube, catalog.component('volcano'))"
2-pod gang job (PodGroup minMember=2) bound by volcano-scheduler in 2.1s on ['kwok-batch-0']
$ kuberep run -e batch-d -s mixed-job-sizes --smoke --seed 42
stack=volcano status=succeeded  jobs_completed 6 [simulated]  pod_scheduling_latency_s p50=1.15
```

After the run: `kubectl get queues.scheduling.volcano.sh` lists only `default` and `root` (the
run's `kuberep-<hash>` queue was deleted by teardown). KWOK's general `pod-complete` stage completes
Volcano-owned pods (owner kind `Job` of `batch.volcano.sh`), confirming the unverified note in
integration-facts §a.

## 3. Volcano → Kueue in place

```
$ kuberep -v stack select kueue -e batch-d                # 44.2 s wall
... delete mutatingwebhookconfiguration volcano-admission-service-*-mutate ...
... helm uninstall volcano -n volcano-system --wait
... delete crd <13 *.volcano.sh CRDs>; delete ns volcano-system, volcano-monitoring
... apply -f .../kueue/releases/download/v0.21.0/manifests.yaml --server-side
... (functional check objects created and deleted)
stack 'kueue' active in 'batch-d' (strategy: in-place)
$ kubectl get crd | grep -c volcano            -> 0
$ kubectl get mutatingwebhookconfiguration,validatingwebhookconfiguration,apiservice | grep -iE 'volcano|kueue'
  only kueue-* webhook configurations and v1beta2(.visibility).kueue.x-k8s.io APIServices
```

First Kueue smoke run showed `admission_wait_s p50=-0.89 s`: the Workload `Admitted`
`lastTransitionTime` is truncated to whole seconds and was compared to a ms client clock. Fixed by a
client-side Workload watch (first observation of `Admitted=True`); rerun: `admission_wait_s p50=0.016 s`.

## 4. Comparison on batch-scheduling (Acceptance D)

```
$ kuberep compare -e batch-d --stacks default,volcano,kueue -s mixed-job-sizes --smoke --seed 42
identical workload inputs: True (checksum 74388d3cfc0d6add...)   all 3 runs succeeded
$ kuberep compare -e batch-d --stacks default,volcano,kueue -s mixed-job-sizes --seed 42
identical workload inputs: True (checksum 8a17effc55530b85...)   all 3 runs succeeded
```

| metric (16 jobs, 51 pods) | default | volcano | kueue |
|---|---|---|---|
| jobs completed | 16 | 16 | 16 |
| queue_wait_s p50 / p95 / max | 26.7 / 100.7 / 100.7 | 17.6 / 113.0 / 113.0 | 13.5 / 103.0 / 103.0 |
| admission_wait_s p50 / p95 | n/a | n/a | 0.019 / 102.9 |
| pod_scheduling_latency_s p50 / p95 | 44.6 / 97.5 | 1.03 / 79.1 | 0.005 / 10.2 |
| placement_span_s | 110.0 | 120.0 | 110.0 |
| makespan_s (simulated) | 132.5 | 160.1 | 149.3 |
| wide (8-pod gang) jobs queue wait | 26.7, 67.7 | 80.7, 113.0 | 73.6, 103.0 |

Artifact (paths rewritten from the scratch results dir to `results/`; files otherwise unchanged):
`examples/results/compare-mixed-job-sizes/`.

Every run's `inputs.switch_check` (contamination check):

```
default {"from": "kueue",   "to": "default", "removed": ["kueue"],   "leftovers": [], "clean": true, "pods_admissible": true}
volcano {"from": "default", "to": "volcano", "removed": [],          "leftovers": [], "clean": true, "pods_admissible": true}
kueue   {"from": "volcano", "to": "kueue",   "removed": ["volcano"], "leftovers": [], "clean": true, "pods_admissible": true}
```

In-place transitions executed on `batch-d` in total:
default→volcano→kueue→default→volcano→kueue→default→volcano→kueue, all clean; the recreate fallback
was never needed. Re-installing Volcano after its CRDs/webhooks were deleted worked every time.

`kuberep down -e batch-d -y` → `environment 'batch-d' destroyed`.

## 5. gpu-scheduling (Acceptance E)

```
$ kuberep down -e batch-d -y && kuberep up gpu-scheduling --name gpu-d       # real 47.2 s
$ kuberep compare -e gpu-d --stacks default,volcano,kueue -s mixed-gpu-jobs --seed 42
identical workload inputs: True (checksum d24fee4b726f6eee...)
jobs_completed: default 20, volcano 19, kueue 19   <- runner stall artifact, see section 7
$ kuberep compare -e gpu-d --stacks default,volcano,kueue -s mixed-gpu-jobs --seed 42 -p stall_s=120
identical workload inputs: True (checksum d24fee4b726f6eee...)   all runs succeeded, 20/20 jobs each
```

| metric (20 jobs, 25 pods, 68 GPUs requested, 32 advertised) | default | volcano | kueue |
|---|---|---|---|
| queue_wait_s p50 / p95 / max | 0.012 / 41.6 / 95.9 | 1.67 / 58.7 / 113.1 | 0.056 / 40.8 / 97.6 |
| admission_wait_s p50 / p95 | n/a | n/a | 0.018 / 40.8 |
| pod_scheduling_latency_s p50 / p95 | 0.007 / 90.7 | 1.02 / 45.4 | 0.003 / 0.004 |
| placement_span_s / makespan_s (sim.) | 106.2 / 149.7 | 123.4 / 169.9 | 108.0 / 155.9 |
| nodes_used | 8 | 5 | 8 |
| placement_by_pool | large 14, medium 7, small 4 | large 16, medium 8, small 1 | small 9, medium 4, large 12 |
| gpu_allocation_ratio_peak / fragmentation / stranded | 0.875 / 1.0 / 4 | 0.75 / 0.0 / 8 | 1.0 / 0.0 / 0 |

Switch checks of the second comparison: `kueue→default removed [kueue]`, `default→volcano`,
`volcano→kueue removed [volcano]`; all `leftovers: []`, `clean: true`, `pods_admissible: true`.

### KAI (optional stack)

```
$ helm upgrade -i kai-scheduler oci://ghcr.io/kai-scheduler/kai-scheduler/kai-scheduler -n kai-scheduler \
    --create-namespace --version 0.19.1 --wait          # manual probe first (33 s)
$ kubectl apply -f kai-job.yaml   # batch/v1 Job, 2 pods x 2 nvidia.com/gpu, schedulerName kai-scheduler,
                                  # label kai.scheduler/queue=default-queue, KWOK toleration
Scheduled  pod/kai-gpu-5s72t  Successfully assigned ... to node kwok-gpu-small-0 at node-pool default
Completed  job/kai-gpu        Job completed
```
Manual uninstall (webhooks first, helm uninstall, CRDs, namespaces) left nothing behind; helm reports
`kai-resource-reservation` namespace, default queues and SchedulingShard as kept (resource policy), hence
those are in the component's uninstall list.

```
$ kuberep -v stack select kai -e gpu-d
INFO kuberep.lab: component kai-scheduler v0.19.1 ready (2-pod Job (1 GPU/pod) bound by kai-scheduler in 2.2s on ['kwok-gpu-small-0'])
$ kuberep compare -e gpu-d --stacks kai,default -s mixed-gpu-jobs --seed 42 -p stall_s=120
| jobs_completed | 17 | 20 |   queue_wait_s p50 0.80 / p95 40.6 (kai) vs 0.005 / 43.8 (default)
| gpu_allocation_ratio_peak | 1.0 | 0.875 |  fragmentation 0.0 vs 1.0 |  stranded 0 vs 4
default run switch_check: {'from': 'kai', 'removed': ['kai-scheduler'], 'leftovers': [], 'clean': True, 'pods_admissible': True}
```
Root cause of 17/20 (repro run `kuberep run -e gpu-d -s mixed-gpu-jobs --seed 42 -p stall_s=200` on kai,
pods/events dumped after 150 s): KAI emitted 6 `Evict podgroup/... Pod ... was preempted and rescheduled
due to bin packing (resource consolidation)` events; evicted Running pods are deleted, which the current
pod observer does not record (K-ARCH-06). The repro run itself completed 20/20.

## 6. Resource footprint (`docker stats --no-stream`, kind node container)

| state | memory | CPU |
|---|---|---|
| batch-d, Kueue installed, idle | 1004 MiB – 1.01 GiB | ~10 % |
| gpu-d right after `up` (default stack) | 617 – 643 MiB | 9–12 % |
| gpu-d during default run | ~730 MiB | ~11 % |
| gpu-d, Volcano installed (during run) | 903 – 944 MiB | 14–103 % (peak during uninstall) |
| gpu-d, Kueue installed (during run) | 947 – 951 MiB | 11–18 % |
| gpu-d, KAI installed (during runs) | 1.15 – 1.25 GiB | 18–30 % |

## 7. Issues found that are outside Agent D's files

* `scenarios/batch.py` stall detection (`stall_s`, default 30 s) stops observation when no pod changes
  state for 30 s, even while bound pods are still inside their declared (simulated) duration. In the
  first `mixed-gpu-jobs` comparison this cut off the last 2-pod gpu-8 job (30–60 s duration) on Volcano and
  Kueue (`jobs_completed 19`, `makespan_s n/a`) - a measurement artifact, not a stack difference. The
  comparison was rerun with `-p stall_s=120`. Suggested fix: do not count bound, not-finished pods whose
  declared duration has not elapsed as "no progress".
* `SchedulingStack.pod_template` shares the `KWOK_TOLERATION` dict object, so rendered-objects.yaml shows
  YAML anchors (`&id001`); harmless, cosmetic.
* Pre-existing `ruff check src` findings in core modules (not touched).

## 8. Integration tests (`tests/integration/test_stacks.py`)

```
KUBEREP_IT_ENV=it-stacks-d .venv/bin/pytest -m integration tests/integration/test_stacks.py -q
```

* First run: failed in the Kueue functional check - `kubectl apply` was refused by the Kueue webhook
  ("connection refused") although `kueue-webhook-service` already had endpoints; the `CommandError` was
  not retried. Fixed in commit eb78bec (`checks._apply` raises `ComponentError`, so `verify()` retries).
* Rerun: `2 passed in 367.38s` (in-place default→volcano→kueue→default with clean switch checks, and
  `compare --stacks default,volcano,kueue` on homogeneous-batch smoke). The env was destroyed by the fixture.
