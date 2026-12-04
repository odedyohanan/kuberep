# Infrastructure backends

A backend owns **cluster lifecycle only**: create, start/stop, readiness, topology, diagnostics,
destroy. It never installs scheduling stacks or workloads. KubeREP does not reimplement
provisioning: it drives [kind](https://kind.sigs.k8s.io) and
[kwokctl](https://kwok.sigs.k8s.io) and adds isolation, ownership and failure handling.

| backend | nodes | capabilities | typical use |
|---|---|---|---|
| `kind` | real (one container per node) | real-containers, real-network, control-plane, image-loading, stop-start | operators/controllers, real networking |
| `kwok` | virtual only (standalone kwokctl, docker runtime) | virtual-nodes, pod-lifecycle-simulation, control-plane, stop-start (+virtual-gpus) | large-scale scheduler / control-plane experiments (`scheduler-large-scale`) |
| `hybrid` | kind control plane + in-cluster KWOK controller | union of kind and kwok | Volcano/Kueue (real controller pods) on virtual fleets |
| `existing` | a cluster you registered | real-containers, real-network, control-plane | your own cluster, explicit opt-in |

Scenarios and components declare `requires_capabilities`; a mismatch is rejected before anything
is provisioned (e.g. a real-network scenario on `kwok` raises `CapabilityError`, exit code 2).
`kind` cannot host virtual pools and `kwok` cannot host real pools (use `hybrid`).

## Versions

| | default | how to choose |
|---|---|---|
| kind / hybrid node image | `kindest/node:v1.36.4@sha256:099e0493…` (kind v0.33.0 release notes, pinned by digest) | `--kubernetes-version v1.35.8` (known digests: v1.37.0, v1.36.4, v1.35.8 are pinned; other versions use `kindest/node:<v>` unpinned; a full image reference is used verbatim) |
| kwok control plane | `v1.36.1` (kwokctl v0.8.0 default) | `--kubernetes-version v1.35.5` → `KWOK_KUBE_VERSION` (kwokctl v0.8.0 has **no** `--kube-version` flag) |

Why 1.36 and not kind's default 1.37: Volcano documents support up to 1.36 and Kueue requires
≥ 1.35. The resolved version is stored in the environment state and in every result's
`environment.json`, and re-attached environments keep it.

## Lifecycle

```
kuberep up PROFILE [--name ENV] [-t POOL.FIELD=VALUE] [--kubernetes-version V]   # create or resume
kuberep status [--all] | kuberep kubeconfig -e ENV
kuberep stop -e ENV ; kuberep start -e ENV          # kind/kwok: containers stopped, state kept
kuberep reset -e ENV                                # workload namespace + stack objects only
kuberep down -e ENV -y                              # destroy (existing: only forget)
```

```python
from kuberep import Lab
with Lab("scheduler-large-scale", name="sls") as lab:     # ephemeral: destroyed on exit
    lab.run("scale-arrivals", smoke=True, seed=42)

lab = Lab("scheduler-large-scale", name="sls", persistent=True).up()   # persistent
lab = Lab.attach("sls")                                                 # later / other process
```

Measured on the validation host (Colima, 8 CPU / 16 GiB): kwok up ≈13 s, stop/start ≈2 s each;
kind single-node up ≈40 s with cached images (≈70 s on the first run), three nodes ≈36 s,
hybrid with 10-300 virtual nodes ≈50 s; kind/hybrid stop ≈12 s, start 4-6 s. See
`docs/resource-requirements.md`.

### Ownership rules

* Each environment has a random **uid**, stored in `KUBEREP_HOME/envs/<env>/state.json` and in
  the cluster as ConfigMap `kube-system/kuberep-env`. It is checked before re-attaching,
  stopping or destroying: a cluster with another uid (e.g. created from another `KUBEREP_HOME`)
  is never adopted or destroyed (`SafetyError`, exit 4).
* `Lab(profile, ...)` always means a **new** environment: it refuses a name that already has
  state (use `Lab.attach`) and `up()` refuses a same-named cluster it did not create.
  Constructing a `Lab` (or `kuberep up --dry-run`) has no filesystem or cluster side effects.
* A `Lab` destroys only what it created: the context manager, `kuberep run exp.yaml` with
  `keep_environment: false` and `kuberep compare --profile` tear down only environments they
  provisioned themselves.
* `Lab.attach` / every CLI lifecycle command works from `state.json` alone (backend, cluster,
  kubeconfig, uid, persisted effective profile including overrides and Kubernetes version). A
  changed or missing catalog entry does not orphan the cluster.
* `kuberep up` on an existing environment resumes it (starts it if stopped) and refuses changed
  topology / version / kubeconfig.
* `down`, `reset` and `component remove` require `--env` when several environments exist (or
  the environment is `existing`); `--yes` uses the current one.

### Cleanup levels

| level | deletes | command |
|---|---|---|
| experiment cleanup | objects labelled `kuberep.dev/run=<id>` in `kuberep-workloads` (also after failure, timeout, Ctrl-C) | automatic |
| reset | the whole `kuberep-workloads` namespace (only if it carries `kuberep.dev/owned-by=kuberep`) **including objects you created in it yourself**, stack queue objects, owned PriorityClasses; other namespaces are never touched | `kuberep reset` |
| component removal | one component KubeREP installed (never one it found pre-installed) | `kuberep component remove` |
| stop | nothing (containers stopped) | `kuberep stop` |
| destroy | the kind/kwok cluster: `kind delete` / `kwokctl delete`, then any container still carrying the cluster's label (`io.x-k8s.kind.cluster=<cluster>` / `com.docker.compose.project=kwok-<cluster>`) | `kuberep down` |

A failed `up` collects diagnostics into `envs/<env>/failed-diagnostics/`, destroys what it
created and marks the state `destroyed`; no containers are left (verified by integration tests).

## Isolation and safety

* Every environment has its own kubeconfig under `KUBEREP_HOME/envs/<env>/kubeconfig`. The
  default kubeconfig (`~/.kube/config` and `$KUBECONFIG`) is never read or written:
  kind runs with `--kubeconfig <env file>`; kwokctl with `KWOK_WORKDIR=<env>/kwok` and
  `--kubeconfig <env>/kwok/kwokctl-kubeconfig.yaml` (a private scratch file), and every kwokctl
  call checksums the default kubeconfig files before/after.
* Every subprocess KubeREP starts gets `KUBECONFIG=<KUBEREP_HOME>/no-default-kubeconfig/config`
  (never created), so a call that forgot `--kubeconfig` sees an empty config instead of your
  current context.
* Managed environments must point at a loopback API server; this is re-checked whenever a
  `Kube` client is built for the environment.
* Cluster names are `kuberep-<env>`; anything else is refused for managed backends.
* kwok: KubeREP picks a free host port for the apiserver (`--kube-apiserver-port`) and verifies
  afterwards that the kubeconfig's port is published by *this* cluster's apiserver container.
  (kwokctl's own choice is per `KWOK_WORKDIR`, so it can collide with other kwokctl clusters.)
  kwokctl v0.8.0 publishes the port on all interfaces and has no bind-address option, so KubeREP
  runs it with a small `docker` wrapper (generated in `envs/<env>/kwok/bin/`) that rewrites the
  `--publish=<port>:6443` of `docker create` to `127.0.0.1:<port>:6443`; kind binds 127.0.0.1 by
  default. The apiserver is therefore reachable from this machine only.
* Cluster and container names are global on the Docker host, environment state is per
  `KUBEREP_HOME`. `up` refuses a same-named cluster that this `KUBEREP_HOME` does not record
  (kwok: detected through the labelled containers, not only `kwokctl get clusters`, which is
  per work directory), and `down` never removes containers of a cluster it did not create.
* kubectl's discovery cache (`KUBECACHEDIR`) and Helm's cache (`HELM_CACHE_HOME`) are redirected
  to `KUBEREP_HOME/cache/`; nothing is written under `~/.kube`.

## Topology mapping

* **kind**: one control-plane node (labelled `kuberep.dev/pool=system`, schedulable when there
  are no workers) plus one worker per real-pool node. The pool label is set through the kind
  config at node registration; zone, GPU model, user labels and taints are then applied with
  `kubectl label/taint nodes -l kuberep.dev/pool=<pool>`. Real-node `cpu`/`memory` fields are
  **not enforced**: kind nodes report the Docker VM's capacity.
* **kwok / hybrid**: virtual pools become `Node` objects named `kwok-<pool>-<i>` with annotation
  `kwok.x-k8s.io/node=fake`, labels `type=kwok`, `kuberep.dev/pool`, `kuberep.dev/node-kind=virtual`
  (+zone, GPU model, user labels), the taint `kwok.x-k8s.io/node=fake:NoSchedule` plus the pool's
  taints, and `capacity == allocatable` = the pool's advertised cpu/memory/pods/GPUs/extended
  resources. Nothing runs on them; pod phases are driven by KWOK stages.
* **hybrid** extras: kindnet and kube-proxy tolerate every taint, so without intervention every
  KWOK node gets two fake system pods. KubeREP patches both DaemonSets with a node affinity
  `kuberep.dev/node-kind NotIn [virtual]`. Fleets larger than 250 nodes get pod subnet
  `10.240.0.0/12` (kind's default /16 yields only 256 node CIDRs).

## `existing` backend (explicit opt-in)

```
kuberep up PROFILE --name mine --kubeconfig FILE --context CTX --allow-existing [--allow-component-install]
```

* `--allow-existing` and `--context` are mandatory. Only that context is stored, minified and
  flattened (`kubectl config view --minify --flatten --context CTX`); other contexts and
  credentials of FILE are never copied. Non-loopback servers are allowed here (it is your
  explicit choice), but never for managed backends.
* The topology is never modified; `stop`/`start` are refused; `down` only removes what KubeREP
  created (owned namespace, owned PriorityClasses, Helm releases it installed) and forgets the
  registration. The cluster itself is never destroyed. `recreate` stack switching is refused.
* Components: installing requires `--allow-component-install`; a component that is already
  present (Helm release, CRD or deployment) but was not installed by KubeREP is never upgraded,
  overwritten or removed (it may be used as `preexisting` when switching stacks). CRDs and
  namespaces are never deleted on an existing cluster.

## Diagnostics of failures

| symptom | KubeREP reports | see |
|---|---|---|
| kind node systemd: "Too many open files" | `PrerequisiteError` (exit 3) naming `fs.inotify.max_user_instances` | troubleshooting.md |
| x509 unknown authority while pulling | hint to `KUBEREP_EXTRA_CA_FILE` | troubleshooting.md |
| kwok apiserver container not running | error with the container's last log lines | troubleshooting.md |
| Docker unreachable | `PrerequisiteError` (exit 3), mentions `DOCKER_HOST` | troubleshooting.md |
| not enough Docker memory | `PrerequisiteError` from the pre-flight with the estimate and free memory | resource-requirements.md |
