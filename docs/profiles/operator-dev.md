# Profile: operator-dev

Status: **validated** (supported; see [support levels](README.md)). Validated end to end on macOS arm64
with Colima (`docs/engineering/evidence/agent-g-operator.md`) and used by the inner-loop benchmark
(`benchmarks/inner-loop/results/`). It covers operators and controllers of any resource, with or
without CRDs; `controller-dev` was merged into it.

## Purpose

Inner development loop for Kubernetes operators (a CRD plus a controller): build the controller
image, load it into a real local cluster, install CRDs/RBAC/Deployment, and run declarative
reconciliation scenarios that measure how the controller converges, heals, reports errors and
recovers from restarts.

```bash
kuberep up operator-dev                                  # single-node kind cluster (~30 s)
kuberep deploy ./examples/operator                       # build -> kind load -> apply -> wait ready
kuberep run --scenario controller-reconciliation         # or: kuberep test
kuberep logs -n greeting-system -l app.kubernetes.io/name=greeting-operator
kuberep undeploy greeting-operator                       # optional
kuberep down -y
```

```python
from kuberep import Lab

with Lab(profile="operator-dev") as lab:          # destroyed on exit (only if this Lab created it)
    lab.deploy("./examples/operator")
    lab.run(scenario="controller-reconciliation").assert_success()
```

## Components

| piece | what | why |
|---|---|---|
| backend | `kind`, topology `single-node-dev` (one control-plane node that runs workloads) | real kubelet + containers; the lightest real cluster |
| `kuberep deploy` | `docker build` -> tag `sha-<image id>` -> `kind load docker-image` -> render -> `kubectl apply` -> wait | one command from source dir to a ready controller |
| scenarios | `controller-reconciliation`, `controller-restart-recovery` (runner type `reconciliation`) | measured convergence instead of "it applied" |
| collectors | controller logs (into `logs/` of every run), Kubernetes events, diagnostics on failure | |

No other components are installed: operator-dev needs nothing beyond kind.

### Decision: no local registry

`kind load docker-image` copies the image into the node's containerd. For one local cluster this is
all that is needed, needs no extra container, port or containerd mirror configuration, and works
offline. KubeREP tags each build with its content (`sha-<first 12 hex of the image ID>`), so a new
build changes the Deployment's pod template and triggers a rollout, while an unchanged rebuild is a
no-op. A registry (ctlptl/kind "local registry" pattern) would only pay off for multi-cluster setups
or build tools that insist on pushing; users who need it can run one themselves and set
`image.build: false` with a pullable image. Consequence: manifests must not use
`imagePullPolicy: Always` for the component image (KubeREP sets `IfNotPresent` when substituting).

### Decision: Chainsaw is not bundled

Chainsaw (kyverno, Apache-2.0) is a good declarative assertion tool for operators, but it is a Go
binary not present by default, its release cadence has slowed, and its value for KubeREP is
assertions - which the `reconciliation` runner already provides **with timing** (Chainsaw asserts
eventual state, it does not measure latency). It is therefore not a dependency and not wrapped. If
you use Chainsaw, run it against the environment's isolated kubeconfig (`kuberep kubeconfig`);
nothing in KubeREP prevents it. (Chainsaw itself was not executed during this work.)

### Rejected / not needed

Tilt and Skaffold (inner-loop file sync; overlap with `kuberep deploy`), envtest (no kubelet, so a
controller cannot run as a pod; still fine for Go unit tests), testcontainers K3s (not kind).

## Component directory: `kuberep-component.yaml`

`kuberep init DIR` writes a starting file from the directory's manifests:
- the manifests: `{kustomize: config/default}` in a kubebuilder layout (any `kustomization.yaml`
  works; `config/default/` is preferred), else the manifest files, without `samples/` and patches;
- the namespace, from the kustomization, a shipped Namespace, the manifests or their RBAC bindings;
- the image repository of the first full Deployment, when DIR has a Dockerfile;
- the Deployments to wait for, each once, with the kustomization's `namePrefix`.

Review it before deploying. Writing the file by hand works too; the full form:

```yaml
apiVersion: kuberep.dev/v1alpha1
kind: DevComponent                     # full schema: `kuberep schema DevComponent`
metadata: {name: greeting-operator}
spec:
  namespace: greeting-system           # created + labelled by KubeREP; deleted on undeploy
  image:
    repository: kuberep.local/greeting-operator   # containers using this repo (any tag) get the built image
    context: .
    dockerfile: Dockerfile
    build_args: {}
  manifests: {paths: [config/crd.yaml, config/rbac.yaml, config/deployment.yaml]}   # or {kustomize: config/}
  crds: [greetings.demo.kuberep.dev]  # CRD *names*, extra to wait for; CRDs in the manifests are added automatically.
                                      # A file path here is rejected. A name not in the manifests or the cluster is
                                      # waited for after the apply (a controller may create it), then fails 30 s
                                      # after the Deployments are ready.
  readiness: {deployments: [greeting-operator], timeout: 180}
  controller:
    deployment: greeting-operator      # restart/stop steps and log collection
    reconcile_log_pattern: 'reconcile \S+ generation=\d+ result=ok.*duration_ms=(?P<duration_ms>[\d.]+)'
    error_log_pattern: 'reconcile \S+ .*result=(error|exception)'
  test:
    scenarios: [controller-reconciliation]   # what `kuberep test` runs
    definition: test/reconciliation.yaml     # ReconciliationTest steps
```

Rules enforced before anything is applied: manifests must not ship `Namespace` objects (one named
`spec.namespace` is dropped, since KubeREP creates it) or use a
namespace other than `spec.namespace`; at least one container must use `image.repository` when an
image is declared; the target environment must have `real-containers` (and `image-loading` when an
image is built) - deploying to a KWOK-only environment is refused with a `CapabilityError`.

Effective manifests (image substituted, labels `kuberep.dev/owned-by=kuberep` and
`kuberep.dev/component=<name>` added) are written to
`$KUBEREP_HOME/envs/<env>/deployments/<name>/rendered/{crds,resources}.yaml` plus
`deployment.json`. `kuberep deploy --dry-run` renders them without Docker or a cluster change. The
deployment record (image, image ID, rendered-manifest sha256, component-file sha256, build / load /
ready timings) is stored in the environment state and copied into `dependency-versions.json`
(`deployed`) of every later run.

## Reconciliation tests

`ReconciliationTest` (schema: `kuberep schema ReconciliationTest`): an object under test
(`resource`), named `dependents`, `steps` and optional `suites`. Step actions: `create`, `patch`
(JSON merge patch), `delete`, `delete-dependent`, `patch-dependent`, `restart-controller` (delete the
controller pods), `stop-controller` / `start-controller` (scale to 0 and back), `wait`. Each step
lists `expect`ations (`target`, `exists`, dotted `fields` with values or matchers `$generation`,
`{$exists}`, `{$contains}`, `{$ne}`, `{$regex}`); `failure: true` marks an induced reconciliation
failure. The object is created in `kuberep-workloads` with the run label; it is deleted after the
run even on failure, and stopped controllers are scaled back.

Override per run: `--param suite=restart-recovery`, `--param definition_file=PATH`,
`--param step_timeout_s=30`, `--param poll_interval_s=0.02`, or inline in Python:
`lab.run("controller-reconciliation", parameters={"definition": {...}})`.

### Testing a controller without CRDs

The object under test can be any kind: a controller that watches built-in objects (ConfigMaps,
Deployments, Services, ...) and mutates or creates others is tested the same way. Example for a
controller that turns annotated ConfigMaps into Secrets (illustrative; no such controller ships with
KubeREP):

```yaml
apiVersion: kuberep.dev/v1alpha1
kind: ReconciliationTest
resource:
  apiVersion: v1
  kind: ConfigMap
  metadata: {name: source, annotations: {example.dev/make-secret: "true"}}
  data: {k: v}
dependents:
  secret: {apiVersion: v1, kind: Secret, name: source-copy}
steps:
  - name: create
    action: create
    expect: [{target: secret, fields: {data.k: {$exists: true}}}]
  - name: restart
    action: restart-controller
  - name: heal
    action: delete-dependent
    target: secret
    expect: [{target: secret}]
  - name: delete
    action: delete
    expect: [{target: secret, exists: false}]
```

`controller-restart-recovery` (suite `restart-recovery`) restarts the controller, then stops it,
changes the desired state while it is down, starts it and measures `catch_up_convergence_s`.

## Metrics (all `measured`)

| metric | meaning |
|---|---|
| `reconcile_latency_s` | create/patch of the object -> all expectations observed (distribution over steps) |
| `create_convergence_s`, `update_convergence_s` | the same split by action |
| `self_heal_s` | dependent deleted / tampered -> restored |
| `error_report_latency_s` | invalid spec -> error visible in status |
| `garbage_collection_s` | object deleted (background propagation) -> dependents gone |
| `controller_recovery_s` | controller pods deleted / scaled up -> new pod Ready and Deployment available |
| `catch_up_convergence_s` | controller started after missing changes -> desired state observed |
| `reconcile_count`, `reconcile_error_count` | log lines matching the component's patterns during the run |
| `controller_reconcile_duration_s` | controller-reported reconcile duration (log group `duration_ms`) |
| `controller_container_restarts` | crash restarts of current controller pods |
| `steps_passed`, `steps_total` | |

Timing method: client-side polling (default every 10 ms) starting when the API write returns; the
reported latency is an upper bound, `steps.jsonl` also gives `latency_lower_bound_s`. On a laptop the
example operator converges in under ~20 ms, so the poll interval dominates the resolution.

## Resource requirements

One kind node container: ~640 MiB memory with the example operator running (docker stats, macOS
arm64, Colima 8 CPU / 16 GiB). Cluster creation ~30 s with the node image cached; first deploy
~6 s (incl. image build), re-deploys ~2 s.

## Artifacts per run

`steps.jsonl` (per-step action/latency/bounds/polls/error), `reconciliation-test.yaml` (effective
definition and its source), `logs/<pod>-<container>.log` (controller logs with timestamps, also of
pods deleted during the run), `dependency-versions.json` (`deployed` record), plus the standard
`metrics.json/csv`, `summary.json`, `report.md`, `commands.jsonl`, `diagnostics/` on failure.

## Limitations

* Single node; no node failures or multi-node scheduling (override the topology to `three-node-dev`).
* Objects removed from the manifests between two deploys are not pruned (undeploy + deploy).
* Latencies are client-side observations with poll-interval resolution; they include API round trips.
* Log-derived counts depend on the component declaring patterns that match its log format.
* The example operator watches all namespaces with a ClusterRole; it has no leader election
  (single replica).
