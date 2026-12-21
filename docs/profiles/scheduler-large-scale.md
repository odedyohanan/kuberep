# Profile: `scheduler-large-scale`

Large virtual node fleets on a standalone KWOK control plane, for scheduling and control-plane
experiments at node counts a laptop cannot run for real.

Status: **validated** (supported; see [support levels](README.md)). Integration tests for the
backend, recorder and control-plane args; used by the agent proof runs and the PKS recipe.

| | |
|---|---|
| backend | `kwok` (kwokctl v0.8.0, docker runtime) |
| control plane | real `kube-apiserver`, `kube-controller-manager`, `kube-scheduler` v1.36.1, etcd 3.6.10 |
| nodes | KWOK virtual nodes, pool `fleet` (catalog topology `large-virtual-fleet`), default **50** nodes of 32 CPU / 128 Gi / 110 pods |
| scheduling stack | `default` (kube-scheduler) only - Volcano/Kueue controllers need real nodes, use `batch-scheduling` |
| scenarios | `scale-arrivals`, `homogeneous-batch`, `batch-burst`, `resource-exhaustion`, `priority-competition` |
| status | experimental; lifecycle validated on darwin-arm64 (see evidence) |

## What is real and what is simulated

* **Real**: API server, etcd, scheduler decisions (bindings), controllers (Job controller,
  node lifecycle), Kubernetes events. Scheduling latency is measured client-side from a watch.
* **Simulated**: node existence/heartbeats and pod phases (KWOK stages). No container runs; pod
  completion follows the declared duration (`pod-complete.stage.kwok.x-k8s.io/delay`). Node
  capacity is advertised only.

## Usage

```
kuberep up scheduler-large-scale --name sls                 # 50 nodes
kuberep up scheduler-large-scale --name sls -t fleet.count=200   # larger fleet, explicit
kuberep run -e sls -s scale-arrivals --smoke --seed 42
kuberep stop -e sls ; kuberep start -e sls                   # ~2 s each
kuberep down -e sls -y
```

```python
from kuberep import Lab
with Lab("scheduler-large-scale", name="sls", topology={"parameters": {"fleet.count": 200}}) as lab:
    print(lab.run("scale-arrivals", seed=42).summary())
```

`--kubernetes-version v1.35.5` selects other control-plane images (`KWOK_KUBE_VERSION`).

## Measured footprint (validation host: macOS arm64, Colima 8 CPU / 16 GiB, images cached)

| fleet | ready in | container memory (5 containers) |
|---|---|---|
| 50 nodes, idle | 13.4 s | 310 MiB |
| 200 nodes, idle | 13.1 s | 357 MiB |
| 200 nodes, 100 jobs / 233 pods running | - | 434 MiB |

The first `up` additionally pulls ~500 MB of images (unpacked) (kube-apiserver, controller-manager,
scheduler, etcd, kwok). Memory grows by roughly 0.3 MiB per idle virtual node and more with
pods/events; the profile's `resources` (base 300 MiB + 1 MiB per node) is a conservative
estimate used by the pre-flight check. Larger fleets are an explicit option (`NodePool.count`
≤ 5000), not a default.

## Limitations

* No containers, networking or resource usage on nodes; GPU/CPU figures are allocations.
* One scheduler (kube-scheduler); scheduler profiles are not yet configurable through KubeREP.
* Pod-lifecycle timing of the vendored KWOK "general" stages includes upstream default jitter for
  pod creation/readiness (see review K-ARCH-04).

Evidence: `docs/engineering/evidence/agent-c-infra.md`.
