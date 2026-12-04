# Resource requirements

All numbers were measured on one validation host: macOS arm64, Colima VM with 8 CPUs / 16 GiB,
Docker 29.5, kind v0.33.0, kwokctl v0.8.0, images already cached. That Docker VM was shared
with other workloads, so treat the numbers as indicative. Memory is the sum of `docker stats`
working-set memory of the environment's containers, sampled 30 s after `kuberep up` returned,
with no experiment running unless stated otherwise.

## Measured footprints

| environment | profile / topology | Kubernetes | `up` wall time | containers | memory |
|---|---|---|---|---|---|
| kind, 1 node | `single-node-dev` style (control plane only, schedulable) | v1.36.4 | 72 s (first run, incl. node image pull); 36-43 s cached | 1 | 497-502 MiB |
| kind, 3 nodes | control plane + 2 workers (pools `worker-a`, `worker-b`) | v1.36.4 | 36 s | 3 | 746 MiB |
| kind, 1 node | as above, `--kubernetes-version 1.35.8` | v1.35.8 | 43 s | 1 | 497 MiB |
| hybrid, 10 virtual | kind control plane + in-cluster KWOK, pool `virt` ×10 | v1.36.4 | 48 s | 1 | 595 MiB |
| hybrid, 100 virtual | pool `virt` ×100 | v1.36.4 | 50 s | 1 | 651 MiB |
| hybrid, 300 virtual | pool `virt` ×300 (pod subnet `10.240.0.0/12`) | v1.36.4 | 49 s | 1 | 703 MiB |
| kwok, 50 virtual | `scheduler-large-scale` default | v1.36.1 | 13.4 s | 5 | 310 MiB |
| kwok, 200 virtual | `scheduler-large-scale -t fleet.count=200` | v1.36.1 | 13.1 s | 5 | 357 MiB |
| kwok, 200 virtual, loaded | 100 Jobs / 233 pods running | v1.36.1 | - | 5 | 434 MiB |

Lifecycle timings on the same host:

| operation | kind 1 node | kind 3 nodes | hybrid 10 / 100 virtual | kwok |
|---|---|---|---|---|
| `kuberep stop` | 11.7 s | 12 s | 11 s / 12 s | ~2 s |
| `kuberep start` (until all nodes Ready) | 6.4 s | 4 s | 6 s / 5 s | ~2 s |

The first `up` of a backend also pulls images: about 1.3 GB (unpacked) for the kind node image and about
500 MB (unpacked) for the kwok control-plane images (kube-apiserver, controller-manager, scheduler, etcd,
kwok).

The numbers are for the bare environment. Scheduling stacks (Volcano, Kueue), Chaos Mesh,
operators and workloads come on top of them. Real pods on kind nodes use real memory, while
pods on virtual nodes use none.

## Rules of thumb

* **Virtual nodes are cheap.** On kwok and hybrid they cost about 0.3-0.6 MiB each when idle,
  which is mostly apiserver and etcd memory. Pods and events add more under load.
* **Real kind nodes are expensive.** The first one costs about 500 MiB, and each extra worker
  about 120-130 MiB. It also uses several inotify instances; see troubleshooting.md, "Too many
  open files".
* 8 GiB of Docker memory is plenty for any single built-in bare environment. Plan for 4 GiB or
  more of headroom on top of that for stacks and workloads.
* Real-node `cpu`/`memory` in a topology are **not** enforced. kind nodes report the Docker VM's
  capacity.

## How KubeREP uses these numbers

`kuberep up` (and `Lab.up()`) estimates the environment's memory before creating anything and
compares it with the memory currently free in the Docker VM, as reported by `docker info` and
`docker stats`:

* The estimate comes from the profile's `spec.resources` when present (`memory_base`,
  `memory_per_real_node`, `memory_per_virtual_node`). Otherwise it uses the per-backend model in
  `kuberep.resources.MODEL_MIB`, which is calibrated to the table above with about 10-15 %
  headroom: kind 560 + 140/worker MiB; hybrid 660 + 140/worker + 1/virtual MiB; kwok 350 +
  1/virtual MiB.
* Too little free memory means `PrerequisiteError` (exit 3). The message gives the estimate and
  the free memory, and names the options: shrink the topology, stop or destroy other
  environments, or enlarge the VM.
* If the capacity cannot be determined, the check never blocks. `KUBEREP_SKIP_RESOURCE_CHECK=1`
  skips it.
* `kuberep up --dry-run` shows `estimated_memory_mib`. `kuberep doctor` shows the VM's CPUs,
  total, used and available memory, and which catalog profiles fit right now.

## Reproducing the measurements

```
kuberep up PROFILE --name m [-t POOL.count=N]
docker stats --no-stream --format '{{.Name}} {{.MemUsage}}' | grep kuberep-m-     # kind / hybrid
docker stats --no-stream --format '{{.Name}} {{.MemUsage}}' | grep kwok-kuberep-m- # kwok
kuberep down -e m -y
```
