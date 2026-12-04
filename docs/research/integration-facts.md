# Integration Facts (verified)

Project: KubeREP — Kubernetes Reproducible Experimentation Platform (`kuberep`, API group `kuberep.dev`).

All facts below were observed on **2026-12-04** by reading upstream source at the stated tag (GitHub API, tarballs, raw release assets), by running `--help` / `version` of the locally installed CLIs, by `docker manifest inspect` against public registries (registry read only), by `helm show chart` against remote repositories, and by `curl -I` for dataset sizes. **No clusters were created and no kubectl command was run against any context.** Anything not verified is marked **unverified**.

Legend: **[src]** = read in upstream source/docs at the given tag; **[cli]** = observed from local CLI; **[reg]** = observed from registry manifest; **[inf]** = inference, not tested.

---

## 0. Locally installed toolchain (observed)

| Tool | Version observed | How |
|---|---|---|
| kind | v0.33.0 (darwin/arm64) | `kind version` |
| kwokctl / kwok | v0.8.0 (darwin/arm64) | `kwokctl --version` |
| helm | **v4.2.3** (Helm 4, not Helm 3) | `helm version` |
| kubectl | client v1.36.3 | `kubectl version --client` |
| docker buildx | not installed (only `docker manifest inspect` was usable) | — |

Upstream latest (GitHub `releases/latest`): kind v0.33.0 (2026-08-26), KWOK v0.8.0 (2026-06-23), Helm v4.3.2 (2026-11-13).

kind v0.33.0 default node image: `kindest/node:v1.37.0@sha256:a1ed56cfb0e7b93589bdf97c8cd566405a265939e3620fc4f5de89adff580ae5`; other published images include `v1.36.4@sha256:099e049362a1526b2db71494e1947aae99bd16290d7c895f2b7ea312e3cbfaed` and `v1.35.8@sha256:07b2536e30b803ed61d1677a79df6115f798ce64c80f9e22f6ed45afd09323c0` [src: kind v0.33.0 release notes]. `kindest/node:v1.37.0` and `v1.36.1` are amd64+arm64 [reg].

### Helm 4 behaviour that matters (from `helm install --help`, v4.2.3) [cli]
- `--server-side` **defaults to true** (server-side apply). `--force-conflicts` exists.
- `--wait` default strategy is `hookOnly` when omitted; `--wait` alone = `watcher` (kstatus); `legacy` also available. `--wait-for-jobs` exists.
- `--atomic` is replaced by `--rollback-on-failure`.
- Always pass `--kubeconfig <path>` (and optionally `--kube-context`); isolate repo state with `--repository-config` / `--registry-config` / `--repository-cache` pointing at a KubeREP-owned directory. Prefer `helm install NAME CHART --repo URL` or OCI references to avoid mutating the user's global repo list.

### kind kubeconfig isolation [cli]
`kind create cluster --kubeconfig <path>` and `kind delete cluster --kubeconfig <path>`: "sets kubeconfig path instead of $KUBECONFIG or $HOME/.kube/config". **Without the flag kind writes into `$KUBECONFIG`/`~/.kube/config` and switches current-context.** KubeREP must always pass `--kubeconfig` (or set `KUBECONFIG` in the subprocess env to a private file).

---

## a. kwokctl v0.8.0 (standalone KWOK clusters)

Source: `kubernetes-sigs/kwok@v0.8.0` (Apache-2.0).

### Kubeconfig — important gotcha
- `kwokctl create cluster --kubeconfig <path>`: help text "The path to the kubeconfig file will be **added to** the newly created cluster and **set to current-context**". The default is computed by `GetRecommendedKubeconfigPath()` = `$KUBECONFIG` if set, else `~/.kube/config` [src: `pkg/utils/kubeconfig/kubeconfig.go` L42-46; `pkg/kwokctl/cmd/create/cluster/cluster.go` L56, L190].
- **By default kwokctl therefore merges a context into the user's kubeconfig and changes current-context.** There is **no `KWOK_KUBECONFIG` env var**; it reads the standard `KUBECONFIG`.
- Context is added only `if flags.Kubeconfig != ""` [src: create/cluster.go L399]. So `--kubeconfig=""` (explicit empty string) **skips touching any kubeconfig**. Same logic for delete: `kwokctl delete cluster --kubeconfig=""` skips `RemoveContext` [src: `pkg/kwokctl/cmd/delete/cluster/cluster.go` L145].
- kwokctl always writes a private per-cluster kubeconfig at `<KWOK_WORKDIR>/clusters/<name>/kubeconfig.yaml` [src: `pkg/kwokctl/runtime/cluster.go` L46 `InHostKubeconfigName = "kubeconfig.yaml"`; `pkg/config/vars.go` L40-43 `WorkDir = env KWOK_WORKDIR (default ~/.kwok)`, `ClustersDir = WorkDir/clusters`]. `kwokctl get kubeconfig --name <n>` prints it.
- **Recommended KubeREP invocation** [inf, built from the above]:
  ```
  KWOK_WORKDIR=<kuberep-state-dir>/kwok \
  kwokctl create cluster --name <n> --kubeconfig="" --runtime docker --wait 5m
  # then use <kuberep-state-dir>/kwok/clusters/<n>/kubeconfig.yaml
  KWOK_WORKDIR=... kwokctl delete cluster --name <n> --kubeconfig=""
  ```
  Setting `KWOK_WORKDIR` also isolates kwokctl's cache and cluster list from the user's own kwokctl state. Also pass `-c <file>` explicitly (default config path is `~/.kwok/kwok.yaml`).

### Runtimes [src: `pkg/config/vars.go` L171-188; cli]
- `--runtime` values: `binary, docker, finch, kind, kind-finch, kind-lima, kind-nerdctl, kind-podman, lima, nerdctl, podman`. Env override `KWOK_RUNTIME`.
- If unset, candidates are `docker, podman` (+`nerdctl` on Linux) then `binary`; first available is used. Pin `--runtime docker` for determinism.
- `binary` runtime downloads darwin/arm64 binaries (kube-apiserver etc. from `github.com/kwok-ci/k8s/releases/download/v1.36.1-kwok.0-darwin-arm64/...`, etcd v3.6.10) — works without Docker on macOS [cli defaults]; not exercised.
- Other env vars (prefix `KWOK_`): `KWOK_KUBE_VERSION`, `KWOK_QUIET_PULL`, `KWOK_WORKDIR`, `KWOK_RUNTIME` [src: vars.go].

### Default Kubernetes version and images (docker runtime) [cli defaults of `kwokctl create cluster --help`]
| Image | arm64? [reg] |
|---|---|
| `registry.k8s.io/kube-apiserver:v1.36.1` | yes (amd64, arm64, ppc64le, s390x) |
| `registry.k8s.io/kube-controller-manager:v1.36.1` | yes |
| `registry.k8s.io/kube-scheduler:v1.36.1` | yes |
| `registry.k8s.io/etcd:3.6.10-0` | yes |
| `registry.k8s.io/kwok/kwok:v0.8.0` | yes (amd64, arm64) |
| optional: `docker.io/prom/prometheus:v3.12.0`, `docker.io/jaegertracing/all-in-one:1.76.0`, `registry.k8s.io/metrics-server/metrics-server:v0.8.1` | not checked (unverified) |
| `--runtime kind`: `docker.io/kindest/node:v1.36.1` | yes |

Supported Kubernetes releases for KWOK v0.8.0: `supported_releases.txt` lists 1.36.1, 1.35.5, 1.34.8, 1.33.12, 1.32.13, … [src].

Useful flags: `--kube-scheduler-config <file>` (custom scheduler profile), `--kube-feature-gates`, `--enable/--disable <component>` (components default `etcd,kube-apiserver,kube-controller-manager,kube-scheduler,kwok-controller`; `prometheus`, `metrics-server`, `jaeger` optional), `--prometheus-port`, `--enable-crds`, `--disable-qps-limits`, `--wait`, `--timeout`, `--quiet-pull` [cli].

### Adding fake nodes
- `kwokctl scale node --replicas N [--param '.allocatable.cpu="4000m"'] [--name <cluster>]` [cli; example in `site/.../pod-priority-and-preemption.demo`].
- Template `kustomize/kwokctl/resource/node.yaml` [src]: default allocatable `cpu: 32, memory: 256Gi, pods: 110`; annotation `kwok.x-k8s.io/node: fake`; labels `type: kwok`, `kubernetes.io/arch: amd64` (**default arch label is amd64**, from `.nodeInfo.architecture`), `kubernetes.io/role: agent`; **no taint**. Extended resources (e.g. `nvidia.com/gpu`) via `--param '.allocatable["nvidia.com/gpu"]=8'` — exact param syntax for keys with dots is **unverified**.
- Simpler and fully controllable: create `v1.Node` objects directly through the Python client (status, labels, taints, capacity), same as in-cluster mode below. KWOK maintains heartbeat for nodes carrying annotation `kwok.x-k8s.io/node=fake`.

### Pod lifecycle stages in kwokctl
- kwokctl loads **default stages only when no `Stage` objects are supplied**: node-initialize + node heartbeat (+lease) + **pod-fast** [src: `pkg/kwokctl/runtime/cluster.go` L183-210]. If you pass any `Stage` in `-c <config.yaml>` (multi-doc YAML of `kwok.x-k8s.io/v1alpha1` Stage objects), **the defaults are replaced entirely**, so the file must also contain the node stages (`kustomize/stage/node/fast/node-initialize.yaml`, `kustomize/stage/node/heartbeat-with-lease/...`).
- Alternative: `--enable-crds=Stage` makes the controller read Stage CRs from the API, then `kubectl apply` stages (same as in-cluster). Exact behaviour when combined with defaults is **unverified**; prefer supplying the complete stage set.
- **pod-fast** semantics [src: `kustomize/stage/pod/fast/*.yaml`]: `pod-ready` immediately sets Running/Ready for any Pending pod bound to a KWOK node; `pod-complete` immediately sets `phase: Succeeded` (exitCode 0) for Running pods **owned by a Job** (`ownerReferences[].kind == Job`); `pod-delete` removes pods with deletionTimestamp. **No delay** — Jobs complete as fast as the controller loop allows. Non-Job pods (Deployment, bare pods, Volcano vcjob pods — owner kind is `Job` of group batch.volcano.sh? see note) run forever.
  - Note [inf]: the selector matches `ownerReferences[].kind == "Job"` without checking apiVersion, so Volcano `batch.volcano.sh/v1alpha1` Job-owned pods should also match. Unverified at runtime. KAI/Kueue plain Jobs match.

---

## b. KWOK inside a real kind cluster

Release assets of v0.8.0 [src: `gh api repos/kubernetes-sigs/kwok/releases/latest`]: `kwok.yaml`, `stage-fast.yaml`, `metrics-usage.yaml`, `kwokctl.yaml`, Helm chart tgz files (`kwok-chart-0.3.0.tgz`, `kwok-stage-fast-chart-0.3.0.tgz`, `kwok-metrics-usage-chart-0.3.0.tgz`), binaries for darwin/linux/windows amd64+arm64.

Install (documented in `site/content/en/docs/user/kwok-in-cluster.md`):
```
kubectl apply -f https://github.com/kubernetes-sigs/kwok/releases/download/v0.8.0/kwok.yaml
kubectl apply -f https://github.com/kubernetes-sigs/kwok/releases/download/v0.8.0/stage-fast.yaml   # "required"
# optional: .../v0.8.0/metrics-usage.yaml
```
- `kwok.yaml` deploys into **`kube-system`**: CRDs, RBAC, Service, Deployment `kwok-controller` (label `app: kwok-controller`), image `registry.k8s.io/kwok/kwok:v0.8.0` (arm64 ✓), healthz on port 10247 (startup/liveness probes), ConfigMap `kwok` [src].
- Embedded `KwokConfiguration` [src: `kustomize/kwok/kwok.yaml`]: `manageAllNodes: false`, **`manageNodesWithAnnotationSelector: 'kwok.x-k8s.io/node=fake'`**, `nodeLeaseDurationSeconds: 40`, `enableCRDs: [Stage, Metric, Attach, …, ResourceUsage, ClusterResourceUsage]` — i.e. stages come from Stage CRs, so applying `stage-fast.yaml` is mandatory or nothing happens.
- `stage-fast.yaml` contains Stages: `node-heartbeat-with-lease`, `node-initialize`, `pod-ready`, `pod-complete`, `pod-delete` [src: grep of release asset].
- Readiness: wait for `deployment/kwok-controller -n kube-system` Available; then create nodes; a fake node turns `Ready` once `node-initialize` runs.

### Fake node conventions (docs `kwok-manage-nodes-and-pods.md`) [src]
```yaml
metadata:
  annotations: {kwok.x-k8s.io/node: fake, node.alpha.kubernetes.io/ttl: "0"}   # annotation is what kwok selects on
  labels: {type: kwok, kubernetes.io/role: agent, node-role.kubernetes.io/agent: "", kubernetes.io/hostname: <name>, ...}
spec:
  taints: [{key: kwok.x-k8s.io/node, value: fake, effect: NoSchedule}]   # "Avoid scheduling actual running pods to fake Node"
status: {allocatable: {...}, capacity: {...}, phase: Running}   # status set at create time
```
- In a **mixed kind+KWOK** cluster the taint is what keeps real workloads off fake nodes. Workloads meant for fake nodes need the toleration `{key: kwok.x-k8s.io/node, operator: Exists, effect: NoSchedule}` and usually `nodeSelector: {type: kwok}`. Volcano's own benchmark templates do exactly this [src: Volcano `benchmark/` at v1.16.1, per research]. SimKube uses a different convention (`type: virtual` selector + `kwok-provider` taint) — do not assume one convention across tools.
- [inf, unverified] DaemonSets that tolerate everything (kind's kindnet / kube-proxy) will create pods on fake nodes; KWOK fakes them Running. They consume the `pods` allocatable slot; account for this in capacity math or add node affinity patches.
- Fake GPUs: put `nvidia.com/gpu: "N"` into `status.capacity`/`allocatable`; schedulers treat it as an extended resource. No device plugin, no real GPU. (Used this way by k8s-gpu-scheduler-benchmark and KAI scale tests.)

### Per-pod timing: the "general" pod stages (WIP upstream)
Files at `kustomize/stage/pod/general/` @ v0.8.0: `pod-create.yaml, pod-init-container-running.yaml, pod-init-container-completed.yaml, pod-ready.yaml, pod-complete.yaml, pod-delete.yaml` (README: "Work In Progress"). **Not shipped as a release asset** — fetch from `https://raw.githubusercontent.com/kubernetes-sigs/kwok/v0.8.0/kustomize/stage/pod/general/<file>` (pin the tag) or vendor them (Apache-2.0, keep notice).
- Names `pod-ready`, `pod-complete`, `pod-delete` collide with stage-fast's names → applying the general files **replaces** the fast ones of the same name. Apply all six (general `pod-ready` requires the `Initialized` condition that general `pod-create` sets).
- Annotations read by the general stages [src]:
  | Stage | delay annotation | jitter annotation | defaults |
  |---|---|---|---|
  | pod-create | `pod-create.stage.kwok.x-k8s.io/delay` | `pod-create.stage.kwok.x-k8s.io/jitter-delay` | 1000 ms / jitter 5000 ms |
  | pod-ready | `pod-ready.stage.kwok.x-k8s.io/delay` | `pod-ready.stage.kwok.x-k8s.io/jitter-delay` | 1000 / 5000 |
  | pod-complete | **`pod-complete.stage.kwok.x-k8s.io/delay`** | **`pod-complete.stage.kwok.x-k8s.io/jitter-delay`** | 1000 / 5000 |
  | pod-delete | `pod-delete.stage.kwok.x-k8s.io/delay` | jitter from `.metadata.deletionTimestamp` | 1000 / — |
  Also `<stage>.stage.kwok.x-k8s.io/weight` annotations.
- general `pod-complete` selector: Running **and** Ready=True **and** owner kind `Job`; result `phase: Succeeded`, exitCode 0. Non-Job pods never complete.
- Value format: string parsed by `time.ParseDuration` (e.g. `"90s"`), or an RFC3339 time (delay = time − now) [src: `pkg/apis/v1alpha1/stage_types.go` L102-120].
- **GOTCHA (contradicts the obvious approach)** [src: `pkg/utils/lifecycle/lifecycle.go` `Stage.Delay` L424-456]: if `jitter <= duration`, the **jitter value is returned instead of the duration**. With the default jitter of 5000 ms, setting only `pod-complete...delay: "60s"` yields an actual delay of **5 s**, not 60 s. To get a deterministic runtime of D, set **both** `pod-complete.stage.kwok.x-k8s.io/delay: D` **and** `pod-complete.stage.kwok.x-k8s.io/jitter-delay: D` (equal values → returns D). For D < 5 s with no jitter annotation the result is uniform in [D, 5 s).
- Delay is measured from when the stage's selector first matches (i.e. after the pod became Ready), not from pod creation [inf from stage semantics].
- Alternative: write a KubeREP-owned Stage (e.g. `kuberep-pod-complete`) with only `durationFrom` on an annotation like `kuberep.dev/duration` and no jitter; this is a supported customization pattern (Stage CRD), fully under KubeREP control.

---

## c. Volcano

| Fact | Value | Source |
|---|---|---|
| Latest stable | **v1.16.1** (2026-11-26); also v1.15.4, v1.14.7 | `gh api repos/volcano-sh/volcano/releases/latest` |
| License | Apache-2.0 | gh api |
| Helm | repo `https://volcano-sh.github.io/helm-charts`, chart **`volcano`**, chart version `1.16.1` (appVersion 1.16.1, no `v`) | `helm show chart volcano --repo ... --version 1.16.1` |
| Installer YAML | `https://raw.githubusercontent.com/volcano-sh/volcano/v1.16.1/installer/volcano-development.yaml` (~1.1 MB) | curl; README |
| Images | `volcanosh/vc-scheduler`, `volcanosh/vc-controller-manager`, `volcanosh/vc-webhook-manager` `:v1.16.1` — **amd64+arm64** | [reg] |
| Namespace | `volcano-system` (YAML also creates `volcano-monitoring`) | installer YAML |
| K8s support (README @v1.16.1) | v1.15: 1.24–1.35; HEAD: 1.24–1.36; **no explicit v1.16 row**; 1.37 not listed | README |

Readiness signals [src: installer YAML v1.16.1]:
1. Job `volcano-admission-init` completes (generates TLS secret `volcano-admission-secret`; a Helm `pre-install,pre-upgrade` hook).
2. Deployments `volcano-admission`, `volcano-controllers`, `volcano-scheduler` Available.
3. Webhooks (all `failurePolicy: Fail`, skip `volcano-system`/`kube-system`): mutating `volcano-admission-service-{queues,jobs}-mutate`; validating `volcano-admission-service-{jobs,queues,podgroups,hypernodes,cronjobs}-validate`. **No pod webhook** by default.
4. Open issue #6306 (2026-11-13): scheduler can report Ready up to ~60 s before its first scheduling cycle → **run a smoke vcjob** as the real readiness check.

API essentials:
- `batch.volcano.sh/v1alpha1` Job: `schedulerName: volcano`, `minAvailable`, `queue`, `tasks[] {name, replicas, template, policies}`, `policies[]`, `maxRetry`, `priorityClassName`, `ttlSecondsAfterFinished`, `plugins` [src: CRD].
- `scheduling.volcano.sh/v1beta1` PodGroup and Queue.
- Queues `root` and **`default` are auto-created by the scheduler** on startup (`--default-queue`, default `"default"`) [src: `pkg/scheduler/cache/cache.go`].
- Plain `batch/v1` Jobs are **only** handled if pod template sets `schedulerName: volcano`; the podgroup controller then auto-creates a PodGroup (gang semantics via PodGroup `minMember`) [src: `pkg/controllers/podgroup/pg_controller.go`].
- KWOK: works; Volcano's own `benchmark/` uses kind + KWOK v0.7.0 with `nodeSelector: {type: kwok}` and the `kwok.x-k8s.io/node` toleration.

Known webhook/cert issues: #6227 (Helm upgrade regenerated CA → x509 errors) **fixed in v1.16.1**; #2079 leftover webhook configs + secret block reinstall after `kubectl delete -f`; CRDs carry `helm.sh/resource-policy: keep` (#5727).

Clean uninstall [inf from above, not executed]: delete vcjobs/podgroups/non-default queues → `helm uninstall volcano -n volcano-system` → delete leftover `volcano-admission-service-*` Mutating/ValidatingWebhookConfigurations → delete CRDs `*.volcano.sh` → delete namespaces `volcano-system` (+`volcano-monitoring`). Do this before tearing down if the cluster is reused; for ephemeral clusters just delete the cluster.

---

## d. Kueue

| Fact | Value | Source |
|---|---|---|
| Latest stable | **v0.21.0** (2026-11-30); patches v0.20.9, v0.19.16 same day | gh api |
| License | Apache-2.0 | gh api |
| Manifest | `https://github.com/kubernetes-sigs/kueue/releases/download/v0.21.0/manifests.yaml` (~974 KB); apply with **`kubectl apply --server-side -f`** | release assets; installation.md |
| Helm OCI | `oci://registry.k8s.io/kueue/charts/kueue --version 0.21.0` (no `v`), needs Helm ≥3.14 | `helm show chart` |
| Image | `registry.k8s.io/kueue/kueue:v0.21.0` amd64, **arm64**, ppc64le, s390x | [reg] |
| K8s | "1.35 or newer ... recommended as only such versions are officially supported and tested" | installation.md |
| Namespace | `kueue-system`; Deployment `kueue-controller-manager`; Services `kueue-webhook-service`, `kueue-visibility-server`; APIService `v1beta2.visibility.kueue.x-k8s.io` | manifests |

**API version gotcha:** v0.21.0 **removed `v1beta1`** from all Kueue CRDs; only **`kueue.x-k8s.io/v1beta2`** is served/stored. Many blog posts and older docs use v1beta1 — they will fail.

Minimal setup (from `site/static/examples/admin/single-clusterqueue-setup.yaml` @v0.21.0):
```yaml
apiVersion: kueue.x-k8s.io/v1beta2
kind: ResourceFlavor
metadata: {name: default-flavor}
---
apiVersion: kueue.x-k8s.io/v1beta2
kind: ClusterQueue
metadata: {name: cluster-queue}
spec:
  namespaceSelector: {}
  resourceGroups:
  - coveredResources: ["cpu", "memory"]
    flavors:
    - name: default-flavor
      resources:
      - {name: cpu, nominalQuota: 9}
      - {name: memory, nominalQuota: 36Gi}
---
apiVersion: kueue.x-k8s.io/v1beta2
kind: LocalQueue
metadata: {namespace: default, name: user-queue}
spec: {clusterQueue: cluster-queue}
```
(For fake GPUs add `nvidia.com/gpu` to `coveredResources` and quotas.)

Plain `batch/v1` Jobs:
- Label `kueue.x-k8s.io/queue-name: <localqueue>`. The Kueue webhook suspends the Job itself; creating it with `suspend: true` is recommended but not required (`tasks/run/jobs.md`).
- `manageJobsWithoutQueueName` defaults to **false** → unlabeled Jobs are ignored.
- Kueue only admits; the pods are then scheduled by kube-scheduler (or whatever `schedulerName` the template sets).
- Workload name: `job-<jobname>-<5 hex>` (truncated to fit) [src: `pkg/controller/jobframework/workload_names.go`]. Find it via ownerReference to the Job, not by name construction.
- Conditions (`apis/kueue/v1beta2/workload_types.go`): `QuotaReserved`, `Admitted`, `Finished`, `Evicted`, `PodsReady`, …
- Admission wait = `Admitted.lastTransitionTime` (status True) − `Workload.metadata.creationTimestamp` [inf]. Re-admission after eviction resets the condition; also metric `kueue_admission_wait_time_seconds` (unverified).
- Kueue's pod webhook `mpod.kb.io` is `failurePolicy: Fail` for all namespaces except `kube-system`/`kueue-system`: **if the Kueue controller is down, pod creation fails cluster-wide.** Readiness must include the webhook (e.g. server-side dry-run create of a ResourceFlavor) [inf].

Clean uninstall (installation.md): while controller still runs, delete Jobs → Workloads → LocalQueues/ClusterQueues → Cohorts/ResourceFlavors/AdmissionChecks/Topologies (finalizers `kueue.x-k8s.io/resource-in-use`, `kueue.x-k8s.io/managed` are only removed by the controller), then `kubectl delete -f manifests.yaml` or `helm uninstall kueue -n kueue-system`.

Volcano + Kueue coexistence: no official doc found (unverified). A queue-labeled Job with `schedulerName: volcano` would be admitted by Kueue, then gang-scheduled by Volcano (two quota systems) [inf]. Prefer one stack per experiment; install/uninstall in order.

---

## e. NVIDIA KAI Scheduler

| Fact | Value | Source |
|---|---|---|
| Repo | `NVIDIA/KAI-Scheduler` **redirects to `kai-scheduler/KAI-Scheduler`** | gh api `.full_name` |
| Latest | v0.19.1 (2026-12-01) | gh api |
| License | Apache-2.0 | gh api |
| Helm OCI | **`oci://ghcr.io/kai-scheduler/kai-scheduler/kai-scheduler --version 0.19.1`** (`oci://ghcr.io/nvidia/kai-scheduler/...` not found) | `helm show chart` |
| Install | `helm upgrade -i kai-scheduler <oci> -n kai-scheduler --create-namespace --version <v>` | README |
| Images | `ghcr.io/kai-scheduler/kai-scheduler/{scheduler,operator,binder,podgrouper,admission}:v0.19.1` amd64+arm64 | [reg] |
| Prereqs | cluster + Helm; GPU Operator only for real GPU workloads | README |
| CRDs | `scheduling.run.ai` Queue v2, PodGroup v2alpha2, BindRequest; `kai.scheduler` Config, SchedulingShard, Topology | chart crds |
| Default queues | `default-parent-queue`, `default-queue` created at install | quickstart |
| Pod targeting | `schedulerName: kai-scheduler` + label `kai.scheduler/queue: default-queue`; don't submit into `kai-scheduler` ns | quickstart |

- kind: upstream e2e uses kind + `fake-gpu-operator` (`oci://ghcr.io/run-ai/fake-gpu-operator/fake-gpu-operator --version 0.2.0`, `backend: fake`) [src: `hack/setup-e2e-cluster.sh`].
- KWOK: upstream scale tests use KWOK v0.6.1 + stage-fast + run-ai kwok-operator + fake-gpu-operator [src: `docs/developer/scale-tests.md`].
- Whether KAI schedules onto KWOK nodes with only static `nvidia.com/gpu` capacity (no fake-gpu-operator) is **unverified**. Running on kind on arm64: images are arm64, so plausible; **not executed**.
- Classification: Optional integration, after Volcano/Kueue.

---

## f. SimKube

| Fact | Value | Source |
|---|---|---|
| Latest | v2.7.1 (2026-11-09); `skctl` 2.7.1 on crates.io | gh api; crates.io |
| License | MIT | gh api |
| AI policy | README "Copyright and licensing" section: the project does **not accept contributions generated wholly or partly by LLM-based code-generation tools** (paraphrased). | README |
| Release binaries | **None**; install `skctl` via `cargo install skctl` (Rust toolchain required) | release assets; docs |
| Images | `quay.io/appliedcomputing/sk-ctrl`, `sk-driver`, `sk-tracer` `:v2.7.1` — **linux/amd64 only** | [reg] |
| Install | kustomize only (`k8s/kustomize/sim`, `k8s/kustomize/prod`); no Helm chart | repo |
| Requirements | K8s ≥1.30, KWOK ≥0.4.0, **cert-manager (required)**, Prometheus operator (kube-prometheus; can be disabled via `skctl --disable-metrics`), kind ≥0.19 with ≥2 nodes | docs/intro/installation.md |

Components: **sk-tracer** (runs in the source cluster, watches configured resources, serves `/export`), **sk-ctrl** (watches `Simulation` CRs, creates namespace, Prometheus CRs, MutatingWebhookConfiguration + cert-manager Certificate, launches the driver Job), **sk-driver** (Job: replays the trace; mutating webhook adds label `simkube.io/simulation`, toleration for the `kwok-provider` taint and nodeSelector `type: virtual`), **skctl** (CLI: `export`, `run`, `delete`, `validate`, `xray`, `crd`).

Trace format: msgpack `.sktrace`, `version: 3`, top-level `{version, config, events:[{ts, applied_objs[], deleted_objs[]}], index}`; `index` holds per-object pod lifecycle data (`{lifecycle: {"Finished": [start, end]}}`) [src: docs/ref/trace-files.md]. Example traces in `examples/traces/`: `bare-pods.sktrace` (4.7 KB), `cronjob.sktrace` (1.8 KB), `dsb-scaling.sktrace` (68 KB) — MIT.

Verdict: small local integration is **not realistic as a default on macOS ARM64** (amd64-only images → emulation, Rust build for skctl, cert-manager + Prometheus operator). Classification: **Architectural reference + Deferred candidate**; a native Python `.sktrace` reader (msgpack) is a cheap optional trace-ingestion source. **Do not contribute upstream.**

---

## g. kube-burner vs ClusterLoader2 → **kube-burner (optional)**

| | kube-burner | ClusterLoader2 |
|---|---|---|
| Latest | v2.9.0 (2026-12-03) | no releases/tags (last commit under `clusterloader2/` 2026-11-29) |
| License | Apache-2.0 | Apache-2.0 |
| Binaries | darwin-arm64, darwin-x86_64, linux-arm64, linux-x86_64, …; image `quay.io/kube-burner/kube-burner:v2.9.0` multi-arch | build from source with Go |
| Metrics | `podLatency` / `serviceLatency` from the API (no Prometheus needed); `local` indexer writes JSON | Prometheus optional; PodStartupLatency API-based |
| Invocation | `kube-burner init -c cfg.yml --uuid <id>` | `--kubeconfig --testconfig --provider kind --report-dir` |

Pick kube-burner as an **optional** API-churn backend (subprocess + JSON). CL2: Architectural reference (SLO/measurement definitions). KubeREP's native Python generator remains the primary path for scheduler experiments (arrival processes, durations via KWOK annotations).

---

## h. Traffic generation → **fortio** (HTTP/gRPC), **iperf3** (throughput)

- fortio v1.77.0 (2026-11-18), Apache-2.0. Image `fortio/fortio:1.77.0` amd64/arm64/ppc64le/s390x [reg]. Release binaries are Linux-only.
- `fortio load -json -` field names (verified at tag v1.77.0):
  - `periodic/periodic.go` `RunnerResults`: `RunType, Labels, StartTime, RequestedQPS` (**string**), `RequestedDuration` (string), `ActualQPS` (float), `ActualDuration` (**int nanoseconds**, Go `time.Duration`), `NumThreads, GoMaxProcs, NumCPU, WarmupCalls, Version, DurationHistogram, ErrorsDurationHistogram, Exactly, Jitter, Uniform, NoCatchUp, RunID, AccessLoggerInfo, ID`.
  - `fhttp/httprunner.go` `HTTPRunnerResults`: + `RetCodes` (map; JSON keys are strings like `"200"`), `IPCountMap, Sizes, HeaderSizes, Sockets, SocketCount, ConnectionStats, AbortOn` + embedded HTTPOptions.
  - `stats/stats.go` `HistogramData`: `Count, Min, Max, Sum, Avg, StdDev, Data[{Start,End,Percent,Count}], Percentiles[{Percentile, Value}]` — **values in seconds**.
- Output streams [src: `cli/fortio_main.go`]: human summary → **stderr**, `-json -` → **stdout**. the pod log API merges both streams → use `-quiet` and parse from the first line starting with `{`; alternatively write `-json /results/out.json` to a volume and retrieve it.
- Job args (composed, untested): `["load","-quiet","-json","-","-qps","100","-c","8","-t","30s","-p","50,90,99,99.9","http://svc.ns:8080/"]`; server side: `fortio server` (ports 8080 HTTP, 8079 gRPC — port numbers unverified).
- Alternatives: k6 v2.4.0 **AGPL-3.0** (avoid as dependency; image multi-arch); locust 2.48.0 MIT (heavier master/worker); iperf3 3.22.1 BSD-style (LBNL) — third-party image `networkstatic/iperf3` multi-arch.
- Traffic only works on **real kind nodes** — KWOK pods have no network namespace.

---

## i. Chaos Mesh → optional, real kind nodes only

- v2.8.9 (2026-11-28), Apache-2.0, actively maintained (177 commits since 2026-06-04).
- Helm repo `https://charts.chaos-mesh.org`, chart `chaos-mesh` 2.8.9.
- kind/containerd values (official docs): `--set chaosDaemon.runtime=containerd --set chaosDaemon.socketPath=/run/containerd/containerd.sock` (chart default is docker). **New in 2.8.9:** default `images.registry` = `cr.chaos-mesh.dev` (proxy) — set `--set images.registry=ghcr.io` explicitly.
- `ghcr.io/chaos-mesh/{chaos-mesh,chaos-daemon,chaos-dashboard}:v2.8.9` amd64+arm64 [reg]; `chaos-coredns` at v0.2.6 multi-arch.
- NetworkChaos needs `sch_netem` on the host kernel (Docker Desktop LinuxKit VM on macOS). docker/for-mac#7138 reported netem missing on 4.26.1, reportedly fixed in 4.27; current status **unverified** → add a preflight (`tc qdisc add dev lo root netem delay 1ms` in a privileged container).
- KWOK pods: no containers/netns → Network/Stress/IO chaos impossible; PodChaos `pod-kill` (API delete) plausibly works (unverified).

---

## j. Dev/test tooling (short verdicts)

| Tool | Version (date) | License | Verdict |
|---|---|---|---|
| testcontainers-python | 4.15.0 (2026-07-24) | Apache-2.0 | Optional test dep. `testcontainers.community.k3s.K3SContainer(image="rancher/k3s:latest")`, privileged, cgroup mount, wait on log "Node controller sync successful", kubeconfig via **`config_yaml()`** (no `get_kubeconfig()`). k3s images multi-arch. Pin a k3s tag. Reference for lifecycle/readiness API ergonomics. |
| ctlptl | v0.9.6 (2026-09-10) | Apache-2.0 | Reference (copy local-registry pattern for kind; avoid extra Go binary). |
| Tilt | v0.37.9 | Apache-2.0 | Rejected as dependency (app inner loop); document as optional user tool. |
| Skaffold | v2.25.0 | Apache-2.0 | Rejected (overlaps Tilt/Helm). |
| Chainsaw | v0.2.15 (2026-05-06) | Apache-2.0 | Optional dev/test dep for operator-dev profile assertions; slowing release cadence. |
| e2e-framework | v0.7.0 | Apache-2.0 | Architectural reference (Go only). |
| envtest | controller-runtime v0.25.3; envtest binaries v1.37.0 incl. **darwin-arm64** | Apache-2.0 | Optional for Go operator tests; no scheduler/kubelet/controllers. |
| podsmith | 0.5.2 (2026-02-17), Alpha, `requires_python <3.14,>=3.10`, repo `kaos/podsmith` | MIT | Architectural reference only (fluent `Manifest[T]` builders, ExitStack `Session`, pytest fixtures); too immature. |
| pytest-kubernetes | 0.9.1 (2026-11-11), `requires_python >=3.11,<3.16`, deps pytest>=9, PyYAML | Apache-2.0 | Optional dev dep / reference; shells out to kind/k3d/minikube + kubectl; `k8s` fixture. |

## k. Research references — see `rejected-and-references.md` (all repos exist; none 404).

Highlights: `kubernetes-sigs/scheduler-library` **exists** (Apache-2.0, v0.2.0-alpha4, Go in-memory what-if scheduling). `kube-scheduler-simulator` stale since 2025-09. `NVIDIA/knavigator` Apache-2.0, KWOK v0.8.0 via `kwok.yaml`+`stage-fast.yaml`, `charts/virtual-nodes`. `sunilmehta-si/k8s-gpu-scheduler-benchmark` MIT, kind v0.33.0 + `kindest/node:v1.37.0` + KWOK v0.8.0, Kueue v0.20.6 / Volcano v1.16.0 / KAI 0.19.0. `Cloudslab/iDynamics` has **no LICENSE** → do not copy code. EnOSlib GPL-3.0.

## l. Trace datasets — see `licensing.md` and table below

| Default catalog candidate | URL | Size | License / redistribution | Schema |
|---|---|---|---|---|
| Alibaba GPU v2023 pod list | `https://raw.githubusercontent.com/alibaba/clusterdata/master/cluster-trace-gpu-v2023/csv/openb_pod_list_default.csv` (pin a commit) | 575,468 B | repo: research/study use, no LICENSE file in subdir → **download on demand only, do not bundle** | header row: `name, cpu_milli, memory_mib, num_gpu, gpu_milli, gpu_spec, qos, pod_phase, creation_time, deletion_time, scheduled_time` (seconds) |
| Google 2011 task_events part 0 | `https://commondatastorage.googleapis.com/clusterdata-2011-2/task_events/part-00000-of-00500.csv.gz` | 4,139,742 B | CC-BY 4.0 → redistributable with attribution | no header: time, missing info, job ID, task index, machine ID, event type, user, scheduling class, priority, CPU request, memory request, disk request, different-machines restriction. Official `SHA256SUM` file in bucket |
| Google 2011 job_events part 0 | `.../clusterdata-2011-2/job_events/part-00000-of-00500.csv.gz` | 752,545 B | CC-BY 4.0 | time, missing info, job ID, event type, user, scheduling class, job name, logical job name |
| Alibaba GPU v2020 pai_task_table | `https://aliopentrace.oss-cn-beijing.aliyuncs.com/v2020GPUTraces/pai_task_table.tar.gz` | 35,514,117 B | subdir LICENSE = CC-BY 4.0; cite NSDI'22; SHA-256 `cd1d6dc3215d2a8607ccf6b6dd952b5db776df86926c73259fea7c1499ac40e5` | job_name, task_name, inst_num, status, start_time, end_time, plan_cpu (600=6 cores), plan_mem (GB), plan_gpu (50=0.5 GPU), gpu_type |
| Azure LLM inference 2023 (code) | `https://raw.githubusercontent.com/Azure/AzurePublicDataset/master/data/AzureLLMInferenceTrace_code.csv` | 320,117 B | CC-BY 4.0 | TIMESTAMP, ContextTokens, GeneratedTokens (arrivals only) |
| SimKube example | `https://raw.githubusercontent.com/acrlabs/simkube/main/examples/traces/dsb-scaling.sktrace` | 67,647 B | MIT | msgpack v3 (not production data) |

Google 2019 trace is BigQuery-only; Alibaba microservices v2022 shards are ~223 MB each (no small file); Azure VM V1/V2 tables 160–440 MB. Google time unit (µs) and event-type codes come from the schema PDF — **unverified** here.

## m. Python libraries (PyPI JSON, 2026-12-04)

| Package | Latest | requires_python | License |
|---|---|---|---|
| kubernetes | 37.0.3 (2026-11-18) | >=3.10 | Apache-2.0 |
| pydantic | 2.14.4 (2026-11-19) | >=3.10 | MIT |
| typer | 0.29.3 (2026-11-26) | **>=3.11** | MIT |
| PyYAML | 6.0.4 | >=3.10 | MIT |
| rich | 15.0.0 | >=3.9 | MIT |
| pytest | 9.2.0 | >=3.10 | MIT |
| numpy | 2.5.5 | **>=3.12** | BSD-3-Clause and others |
| testcontainers | 4.15.0 | >=3.10 | Apache-2.0 |

kubernetes client README: client 37.y fully supports k8s 1.37; 1.36 and below are "+-" (most features work). Core/batch APIs used by KubeREP are stable across these.

---

## Recommended pins (proposal for the architect)

| Component | Pin | Why |
|---|---|---|
| kind | v0.33.0 | installed, latest |
| Kubernetes node image | `kindest/node:v1.36.4@sha256:099e0493...` (default) | inside Volcano's documented range (HEAD 1.24–1.36) and Kueue's ≥1.35; matches kwokctl default minor (1.36.1). 1.37 is not in Volcano's matrix. |
| KWOK | v0.8.0 (`kwok.yaml`, `stage-fast.yaml`, general stages from tag) | latest |
| Volcano | Helm chart `volcano` 1.16.1 | cert fix #6262 |
| Kueue | v0.21.0 manifests (server-side apply) or OCI chart 0.21.0 | v1beta2 only |
| KAI | OCI chart 0.19.1 | optional |
| Chaos Mesh | chart 2.8.9 + `images.registry=ghcr.io` | optional |
| fortio | `fortio/fortio:1.77.0` | |
| kube-burner | v2.9.0 | optional |
| Python | >=3.11 (typer); numpy optional or require 3.12 | |
