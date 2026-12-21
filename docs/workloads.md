# Workload files

A batch scenario can replay a workload you wrote yourself: a `BatchWorkload` JSON file
(`src/kuberep/workloads/model.py`). Your project generates it (from a trace, a model, a notebook) and
KubeREP owns the format and the replay.

```python
from kuberep import Lab
from kuberep.workloads.model import BatchWorkload, Job

wl = BatchWorkload(name="mine", generator="my-generator", seed=7, jobs=[
    Job(id="w0", arrival_s=0.0, object="pod", cpu="500m", memory="256Mi",
        cpu_limit="1", memory_limit="512Mi", duration_s=120,
        usage={"cpu": {"profile": "square", "base": 100, "peak": 900, "period_s": 30, "on_s": 10},
               "memory": {"profile": "ramp", "base": 64, "peak": 400, "period_s": 60}}),
])
open("workload.json", "w").write(wl.model_dump_json())
with Lab("my-profile") as lab:
    lab.run("homogeneous-batch", workload_source="file", workload_file="workload.json")
```

The profile must list `file` in `spec.workload_sources` (a project recipe can add it with
`extends`). The run copies the workload to `workload.jsonl` and records its checksum.

## Job fields

| Field | Meaning |
|---|---|
| `id`, `arrival_s` | Unique id; submission time in seconds from the run start. |
| `cpu`, `memory` | Per-pod requests (what the scheduler sees). |
| `cpu_limit`, `memory_limit` | Optional per-pod limits. |
| `duration_s` | Running time. On KWOK the pod completes this long after it turns Running. |
| `object` | `job` (default): a batch/v1 Job or the stack's job object. `pod`: one bare pod with no job controller (`replicas` 1, default stack only, not replaced when preempted). |
| `usage` | Optional synthetic usage, below. |
| `replicas`, `min_available`, `gpus`, `extended`, `priority`, `priority_class`, `queue`, `node_selector`, `workload_class`, `source` | As in generated workloads. |

## Synthetic usage (KWOK)

`usage.cpu` (millicores) and `usage.memory` (MiB) each take a profile. `t` is seconds since the pod
was created:

| Profile | Usage at t |
|---|---|
| `constant` | `base` |
| `ramp` | `base + (peak - base) * min(t / period_s, 1)` |
| `square` | `peak` if `floor(t) mod period_s < on_s`, else `base` |

KubeREP writes the parameters as `usage.kuberep.dev/*` pod annotations, and the KWOK usage model
(`catalog/kwok/usage.yaml`) turns them into pod and node usage. `kuberep.workloads.usage` computes the
same values in Python, so ground truth does not depend on scrape timing. Pods without a profile report
1m CPU and 1Mi memory.

Usage is synthetic, never a measurement. It applies to virtual (KWOK) targets only; on real targets it
is ignored with a note in the result.

The KWOK controller serves the gauges `kuberep_pod_cpu_usage_cores`, `kuberep_pod_memory_usage_bytes`,
`kuberep_node_cpu_usage_cores` and `kuberep_node_memory_usage_bytes`. On the `kwok` and `hybrid`
backends the `observability` component scrapes them (job `kwok-usage`). On hybrid the KWOK controller is
a pod, so KubeREP exposes its port on the kind node as NodePort 32247 (Service
`kube-system/kuberep-kwok-metrics`) and Prometheus scrapes that, not the API server.
