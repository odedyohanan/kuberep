# Scheduling stacks

A KubeREP *scheduling stack* is a composition of layers, not "a scheduler". The same canonical
`Job` (see `workloads/model.py`) is rendered by each stack's adapter into stack-native objects;
anything an adapter cannot honour is reported as a `semantic_note` in the result, never dropped.

```
stack    admission              queue manager                pod scheduler        job controller
default  -                      -                            kube-scheduler       batch/v1 Job
volcano  -  (enqueue gate*)     Volcano Queue (per run)      volcano-scheduler    Volcano Job (batch.volcano.sh)
kueue    Kueue Workload         ClusterQueue + LocalQueue    kube-scheduler       batch/v1 Job (suspended until admitted)
kai      -                      KAI default-queue            kai-scheduler+binder batch/v1 Job (KAI pod-grouper -> PodGroup)
```
`kai` (NVIDIA KAI Scheduler) is an optional, GPU-oriented stack offered by the `gpu-scheduling` profile.
\* Volcano's `enqueue` action is a job-level resource gate but exposes no timestamp, so KubeREP does
not report an admission wait for Volcano.

`kuberep stack list` prints the layers and documented semantics of every registered stack.

## Pinned versions

| stack | component | version | install mechanism |
|---|---|---|---|
| volcano | `volcano` | v1.16.1 | Helm chart `volcano` 1.16.1 from `https://volcano-sh.github.io/helm-charts` |
| kueue | `kueue` | v0.21.0 | release `manifests.yaml`, `kubectl apply --server-side` (API `kueue.x-k8s.io/v1beta2` only) |
| kai | `kai-scheduler` | v0.19.1 | OCI Helm chart `oci://ghcr.io/kai-scheduler/kai-scheduler/kai-scheduler` 0.19.1 (operator creates the other deployments) |

## Semantics comparison

| canonical field / behaviour | default | volcano | kueue |
|---|---|---|---|
| object rendered | `batch/v1` Job | `batch.volcano.sh/v1alpha1` Job, one task | `batch/v1` Job, `suspend: true`, label `kueue.x-k8s.io/queue-name` |
| `replicas` | parallelism = completions | task replicas | parallelism = completions |
| `min_available` (gang) | ignored, note emitted | `minAvailable` (pods bound only when that many fit at once); `1` when not set, because Volcano would otherwise default it to all replicas | quota admission is all-or-nothing per job, but pod placement is **not** gang; note emitted |
| `queue` | ignored, note emitted | mapped to the run's Volcano Queue (note if different) | mapped to the run's LocalQueue (note if different) |
| `priority` | PriorityClass, kube-scheduler preemption | PriorityClass on job + pods; **no preemption** (scheduler config has no preempt/reclaim action) | PriorityClass = Workload priority (orders the queue); Kueue preemption off (`withinClusterQueue: Never`), kube-scheduler may still preempt bound pods |
| preempted pod | replaced (podFailurePolicy ignores `DisruptionTarget`) | n/a (no preemption) | replaced (same podFailurePolicy as default) |
| quota | none | Queue without `capability` (whole cluster) | per-pool ResourceFlavor, nominalQuota = advertised capacity × count − DaemonSet requests on those nodes |
| pending demand | Pending pods | Pending pods (Volcano creates pods immediately) | suspended Jobs **without pods** - pod-level pending metrics see zero demand; use per-job metrics |
| node choice | kube-scheduler scoring | volcano-scheduler plugins (predicates, nodeorder, binpack, DRF, proportion) | flavor (pool) chosen by Kueue in order: CPU-only pools, then GPU pools by GPUs/node; node chosen by kube-scheduler |
| admission time | n/a | n/a | client-side watch: first observation of Workload `Admitted=True` (ms); fallback `lastTransitionTime` (1 s) |

KAI (optional): renders a `batch/v1` Job with `schedulerName: kai-scheduler` and pod label
`kai.scheduler/queue: default-queue`; `min_available` and `queue` are reported as notes (KAI's pod-grouper
decides the gang size of batch/v1 Jobs), preempted pods are replaced (same podFailurePolicy as default),
no admission time. Validated onto KWOK nodes with static `nvidia.com/gpu` capacity (no fake-gpu-operator).

Consequences worth keeping in mind when reading a comparison:

* Kueue's quota is aggregate per pool. Per-node fragmentation is invisible to it, so an admitted job
  can still have Pending pods (e.g. 8-CPU nodes minus 100m kindnet requests fit three 2-CPU pods, while
  the pool quota counts four).
* Volcano's gang semantics make wide jobs wait until enough capacity is free at once; the default stack
  places them partially. Neither is "better" - they answer different questions.
* Volcano schedules in sessions (1 s period), so its pod scheduling latency floor is ~1 s by design.

## Stack-level objects and cleanup

| stack | `setup()` creates (labels `kuberep.dev/owned-by=kuberep`, `kuberep.dev/run=<id>`) | `teardown()` deletes |
|---|---|---|
| volcano | Queue `kuberep-<hash(run)>` (waits until `status.state=Open`) | run-labelled vcjobs, podgroups, queue |
| kueue | ResourceFlavor per virtual pool, ClusterQueue `kuberep-<hash(run)>`, LocalQueue `kuberep` | Jobs → Workloads → LocalQueue → ClusterQueue → ResourceFlavors (Kueue's finalizer order, while the controller runs) |
| kai | nothing (uses KAI's `default-queue`) | nothing beyond the run-labelled Jobs |

`kuberep reset` calls `teardown()` with run `*`, i.e. every KubeREP-owned stack object.

## Switching stacks

`kuberep stack select NAME [--strategy in-place|recreate]`, `Lab.use_scheduling_stack(...)`, or
`kuberep compare --stacks default,volcano,kueue`.

In-place switch, in order:
1. `reset()` - delete the workload namespace, stack teardown of the old stack (controller still running), owned PriorityClasses.
2. Uninstall components of the old stack the new one does not use. Webhook configurations are deleted
   **first** (Kueue's pod webhook `mpod.kb.io` is `failurePolicy: Fail` for every namespace except
   `kube-system`/`kueue-system`; with the controller gone, pod creation would fail cluster-wide), then the
   Helm release / manifest, the Kueue visibility `APIService` (an orphaned aggregated API breaks discovery
   and namespace deletion), CRDs by group, namespaces.
3. **Contamination check** (`scheduling.checks.verify_removed`): no webhook configuration, CRD,
   namespace, deployment or cluster-scoped leftover of the removed component, and no pod still using the
   old stack's `schedulerName`. If anything is left, the switch falls back to `recreate` automatically.
4. Install + wait for readiness (deployments Available, CRDs present, webhook service endpoints) +
   functional check (a real job through the new stack).
5. `pods_admissible`: server-side dry-run pod create in the workload namespace (runs every pod webhook).

The record of steps 2–5 is stored in `Lab._switch_check` and in every result's
`inputs.switch_check` (`from`, `to`, `removed`, `leftovers`, `clean`, `fallback`, `pods_admissible`);
`inputs.switch_strategy` records the strategy actually used.

Validated transitions (hybrid backend, see `docs/engineering/evidence/agent-d-scheduling.md`):
default→volcano→kueue→default→volcano→kueue→default→volcano→kueue (batch-scheduling) and
default→volcano→kueue→default→volcano→kueue→default→kai→default (gpu-scheduling), each in one cluster,
all with empty leftovers; the recreate fallback was never triggered.
Volcano and Kueue are never installed together by KubeREP (one stack at a time); their coexistence is
untested upstream.

## Adding a custom stack

No core change is needed:

```python
# mystack.py
from kuberep.scheduling import register
from kuberep.scheduling.base import RenderContext, Rendered, SchedulingStack


class MyStack(SchedulingStack):
    NAME = "my-scheduler"
    DESCRIPTION = "kube-scheduler replaced by my-scheduler for batch Jobs"
    COMPONENTS = ["my-scheduler"]          # catalog Component ids (YAML on KUBEREP_CATALOG_PATH)
    SCHEDULER_NAME = "my-scheduler"        # used by the post-switch contamination check
    LAYERS = {"admission": None, "queue_manager": None,
              "pod_scheduler": "my-scheduler", "job_controller": "batch/v1 Job controller"}
    SEMANTICS = ["No gang scheduling.", "Scores nodes by ..."]

    def render(self, job, ctx: RenderContext) -> Rendered:
        notes = []
        if job.min_available and job.min_available > 1:
            notes.append(f"{job.id}: min_available ignored")
        obj = {"apiVersion": "batch/v1", "kind": "Job",
               "metadata": {"name": job.id, "namespace": ctx.namespace, "labels": self.labels(job, ctx)},
               "spec": {"parallelism": job.replicas, "completions": job.replicas, "backoffLimit": 0,
                        "template": self.pod_template(job, ctx, scheduler_name="my-scheduler")}}
        return Rendered([obj], notes)

    # optional: setup()/teardown() for queues etc. (label everything with kuberep.dev/run=ctx.run_id),
    # job_times() if the stack has an admission layer


register(MyStack)
```

Load it with `KUBEREP_PLUGINS=mystack` (module on `PYTHONPATH`) or an entry point in group
`kuberep.stacks`. Give its component a `functional_check` (register with
`@functional_check("name")` from `kuberep.components`) that pushes a real pod through the scheduler -
readiness must never be just "helm succeeded" - and list webhook configurations / CRD groups /
namespaces under `uninstall` so in-place switching can prove it is gone.
