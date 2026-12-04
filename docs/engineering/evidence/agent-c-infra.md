# Evidence: Agent C, infrastructure and cluster lifecycle

Validation host: macOS arm64, Colima VM (8 CPUs / 16 GiB, Ubuntu, Docker 29.5.2), shared with
other agents' clusters. Tools: kind v0.33.0, kwokctl v0.8.0, kubectl v1.36, Python 3.11.

Every command ran with:
- a fake `HOME` whose `~/.kube/config` holds a fake remote context;
- a fake `KUBECONFIG` pointing at a second fake file;
- `KUBEREP_HOME=<checkout>/.kuberep`, which is git-ignored and visible to the Docker VM;
- `KUBEREP_EXTRA_CA_FILE` pointing at the CA of the network's TLS-intercepting proxy.

SHA-256 of both fake kubeconfig files was `eec8925a001e36a1…` before and after every session
below. They were never modified. Environment names end in `-c`. Every environment was destroyed
afterwards, and `docker ps -a` showed no leftover `kuberep-*-c` containers.

Paths and host names are elided. "→" separates a command from its observed result.

## Backends

| item | command | result |
|---|---|---|
| kind, single node, pinned default image | `kuberep up <kind single-node profile> --name ks-c` | ready in 72 s (first run, image pull) or 36-43 s (cached). Server v1.36.4 from `kindest/node:v1.36.4@sha256:099e0493…`. A pause/workload image pull through the proxy CA worked (`KUBEREP_EXTRA_CA_FILE`). 1 container, 497-502 MiB |
| kind, 3 nodes (pools worker-a/worker-b, labels and taints) | `measure.sh infra-kind-three k3-c` (fixture catalog) | ready in 36 s, 3/3 Ready, 746 MiB. Pool labels `kuberep.dev/pool`, `kuberep.dev/node-kind`, zone and taints were checked by the integration test `test_kind_three_node_pool_labels_and_taints` (PASSED) |
| kind, version selection | `kuberep up infra-kind-single --name kv-c --kubernetes-version 1.35.8` | server `v1.35.8`, ready in 43 s, 497 MiB |
| kwok, `scheduler-large-scale`, 50 nodes | `kuberep up scheduler-large-scale --name sls-c` | ready in 13.4 s, 50/50 Ready, 5 containers, 310 MiB |
| kwok, 200 nodes | `... -t fleet.count=200` | ready in 13.1 s, 357 MiB idle. With 100 jobs (233 pods) running: 434 MiB |
| kwok, version selection | integration `test_kwok_kubernetes_version_selection` (`kubernetes_version="1.35.5"`) | server `v1.35.5`; state records `v1.35.5` (PASSED) |
| kwok runs | `kuberep run -e sls-c -s scale-arrivals --smoke --seed 42`; `-s homogeneous-batch -p jobs=100` | exit 0; Scheduled events from default-scheduler |
| hybrid, 10 / 100 / 300 virtual nodes | `measure.sh infra-hybrid hyN-c -t virt.count=N` | ready in 48 / 50 / 49 s. 11 / 101 / 301 nodes Ready. Memory 595 / 651 / 703 MiB |
| hybrid, kindnet/kube-proxy on KWOK nodes (K-ARCH-20) | same runs, `kubectl get pods -n kube-system -o wide` | kindnet tolerates everything (`[{"operator":"Exists"}]`). With KubeREP's node-affinity patch, 0 DaemonSet pods ran on `kwok-*` nodes and 2 pods ran in total, for 10, 100 and 300 nodes |
| hybrid, pod CIDRs beyond 256 nodes | `cidr.sh` (300 virtual nodes) | controller-manager `--cluster-cidr=10.240.0.0/12`. 301/301 nodes had a podCIDR after 30 s. 0 `CIDRNotAvailable` events. The /16 default limit of 256 nodes is arithmetic and was not reproduced |
| existing backend | `kuberep up <profile> --name ex-c --kubeconfig <ks-c kubeconfig> --context kind-kuberep-ks-c --allow-existing` | without `--allow-existing` → exit 4. Without `--context` → exit 2. `--dry-run` created no directory. The stored kubeconfig has only that context. `component install` without `--allow-component-install` → exit 4. `stop` → exit 4. Implicit `down` with 2 environments → exit 2. `down -e ex-c -y` forgot the registration, and the kind cluster `kuberep-ks-c` still served. Integration test `test_existing_backend_registration_never_destroys` PASSED |

## Lifecycle

| item | result |
|---|---|
| kwok stop/start | about 2 s each. Nodes Ready afterwards. The port is re-asserted on start |
| kind stop/start, 1 node | stop 11.7 s, start 6.4 s. Start used to print urllib3 SSL EOF tracebacks; it now waits quietly (fix below) |
| kind stop/start, 3 nodes | stop 12 s, start 4 s, 3/3 Ready |
| hybrid stop/start, 10 / 100 nodes | stop 11 / 12 s, start 6 / 5 s, 11/11 and 101/101 Ready |
| re-attach across processes | `test_kwok_attach_across_processes` PASSED: a subprocess runs `Lab.attach(name).status()` |
| CLI resume | `kuberep up` on an existing environment resumes it. Changed topology, version or kubeconfig → exit 2 |
| reset | `test_kwok_reset_and_run_cleanup_keep_unowned_objects` PASSED. An unowned ConfigMap in another namespace and an unowned PriorityClass survive both run cleanup and reset |
| ephemeral context manager | `test_scheduler_large_scale_ephemeral_context_manager` PASSED. The cluster is gone after `with Lab(...)` |

## Safety (Acceptance I)

- Default kubeconfig: the checksums above, plus the unit tests in `tests/unit/test_infra_safety.py`.
  Every subprocess gets `KUBECONFIG=<KUBEREP_HOME>/no-default-kubeconfig/config`, a file that is
  never created. It also gets `KUBECACHEDIR` and `HELM_CACHE_HOME` under
  `KUBEREP_HOME/cache` (QA-017). After an up/run/reset/down cycle, the fake `~/.kube` contained
  only `config` and `alt-config`.
- Non-loopback kubeconfigs are rejected for managed backends (unit tests).
  `assert_local_cluster` runs again whenever `Lab.kube` is built.
- The cluster-name prefix is enforced: names other than `kuberep-*` are refused for managed
  backends (unit test).
- Owned-only cleanup: see reset above.
- Same environment name in two `KUBEREP_HOME`s (QA-003): `qa3.sh`. Home A ran `up tw-c` → 0.
  Home B ran `up tw-c` → exit 4, "a cluster named 'kuberep-tw-c' already exists but is not
  recorded…". Home B ran `down` → exit 1, "no KubeREP environment". Afterwards A still served 3
  nodes. Before the fix this test hung for 300 s and broke A's apiserver.
- Env uid: `test_kwok_uid_mismatch_blocks_down` PASSED. A foreign uid in `kube-system/kuberep-env`
  causes `SafetyError`, and the cluster is kept. `test_kwok_other_home_cannot_adopt_or_destroy`
  PASSED.
- kwok apiserver bind address (QA-002): `docker port kwok-kuberep-qa-c-kube-apiserver 6443/tcp`
  → `127.0.0.1:50942`. Before the fix it was `0.0.0.0:…` and `[::]:…`.
- Failed `up` leaves nothing:
  - `test_kwok_failed_up_leaves_no_containers` and `test_kind_failed_up_leaves_no_containers`
    PASSED. They use a component that never becomes ready.
  - A kind node failure caused by inotify exhaustion was diagnosed in 5 s with exit 3, and 0
    containers were left.
  - kwok with a `KUBEREP_HOME` the VM cannot see failed in 8 s with the shared-directory hint,
    and 0 containers were left (QA-015).

## Failure handling (Acceptance H)

```
$ PATH=<venv only> kuberep up infra-kind-single --name nt-c
error: required tool 'docker' not found on PATH          → exit 3 (with install hint)
$ DOCKER_HOST=unix:///nonexistent.sock kuberep up infra-kwok-small --name nd-c
error: the Docker-compatible container runtime is not reachable (DOCKER_HOST=unix:///nonexistent.sock)  → exit 3
$ kuberep up infra-kwok-small --name bad-c -t small.count=-1
error: invalid configuration in topology parameters:
  - pools.0.count: Input should be greater than or equal to 0   → exit 2
$ kuberep up nonexistent-profile --name np-c             → exit 2 (lists available profiles)
```

- Timeout: `test_kwok_run_timeout_collects_diagnostics_and_cleans_up` PASSED. The summary
  status is `timeout`, `diagnostics/` is written, and 0 run objects are left.
- SIGINT: `test_kwok_sigint_interrupts_run_and_cleans_up` PASSED. The test runs `kuberep run` as
  a subprocess and sends `send_signal(SIGINT)`. Result: exit 130, summary `interrupted`,
  diagnostics written, 0 run objects left.

## Test runs

- `pytest -m integration tests/integration/test_backends.py` with `KUBEREP_TEST_SUFFIX=c`: all
  18 tests passed. The 12 kwok tests and the 6 kind/existing/hybrid tests ran in separate
  sessions so that only one cluster ran at a time. Failures seen before the final runs, and
  fixed: test node-name collisions with the environment's own pool, a transient `not-ready`
  taint, an unnormalized version string, the race on writing the kube-system marker, and the
  hybrid node count.
- `pytest -q` (unit): all tests pass. `ruff check src tests`: clean.

## Defects found and fixed (this branch)

| defect | fix |
|---|---|
| kwokctl picks the apiserver port per `KWOK_WORKDIR`, so it collides with other kwokctl clusters (QA-002) | KubeREP picks a free port (loopback bind plus every docker-published port) and verifies that the kubeconfig port belongs to its own apiserver |
| kwokctl publishes the apiserver on 0.0.0.0 and has no bind option (QA-002) | kwokctl runs with a generated `docker` wrapper on PATH that rewrites `--publish=<port>:` in `docker create` to `127.0.0.1:` |
| `kwokctl create --wait` exits 0 after 5 minutes of crash-looping | no `--wait`. KubeREP watches the container's state and restart count, and fails fast with the last log lines and a hint (QA-015) |
| `kwokctl delete --kubeconfig ""` fails, so `down` and failed-`up` cleanup left clusters behind (QA-001) | delete uses a private scratch kubeconfig. Labelled leftover containers and the network are removed. A cluster created from another home is never removed |
| kwok `exists()` only saw clusters of its own `KWOK_WORKDIR`, so the same name in another home collided (QA-003) | it also checks for labelled containers on the Docker host |
| kwokctl v0.8.0 has no `--kube-version` | `KWOK_KUBE_VERSION` is set. Versions are normalized to `vX.Y.Z` |
| env marker written before `kube-system` exists (404) | readiness waits for the `kube-system` namespace |
| kind start printed SSL EOF tracebacks | transient errors are retried quietly in `wait_for` |
| kind failures such as inotify exhaustion and x509 were opaque | `kind create --retain`, node logs saved to the env directory, and `PrerequisiteError` with the fix (`fs.inotify.max_user_instances`, `KUBEREP_EXTRA_CA_FILE`) |
| real-node labels and taints depended on kind's node-name ordering | pool labels are set in the kind config, and labels and taints are applied by selector. The code waits for real nodes to register, counting only real nodes (hybrid) |
| hybrid: kindnet and kube-proxy ran fake pods on every KWOK node; pod CIDRs ran out above 256 nodes (K-ARCH-20) | node-affinity patch `kuberep.dev/node-kind NotIn [virtual]`. Pod subnet `10.240.0.0/12` above 250 nodes |
| architecture review K-ARCH-01/02/08/11/14/18 | existing backend needs `--context` (minified, stored with 0600 permissions) and has no side effects in `__init__` or `--dry-run`. Per-component ownership, so non-owned releases are never upgraded or removed, CRDs are never deleted, and recreate is refused. Env uid lives in state and in ConfigMap `kube-system/kuberep-env`, and is verified before adopt, stop or destroy. `Lab(profile)` never adopts. Ephemeral labs destroy only what they created, and `compare --profile` uses `lab.created`. Lifecycle works from `state.json` alone. Subprocess `KUBECONFIG` is isolated. Namespace ownership is checked before reuse or deletion. Recreate rebuilds from the persisted spec and compares server versions. Destructive commands need `--env` when there are several environments or the environment is `existing` |
| kubectl and helm caches were written to the user's home (QA-017) | `KUBECACHEDIR` and `HELM_CACHE_HOME` are set under `KUBEREP_HOME/cache` |
| `reset` empties the whole workload namespace (QA-018) | documented in `reset --help` and `docs/backends.md` |

## Changes outside the infra files

These are in `lab.py` and `cli.py`. My `lab.py` changes are limited to the methods agreed with
the lead (`__init__`, `attach`, `up`, `down`, `stop`, `start`, `__exit__`, the recreate branch
of `use_scheduling_stack`, `status`), plus `reset`, `install_component`, `remove_component` and
helpers. In `cli.py`, the changed commands are:
- `up`: `--context`, `--allow-component-install`, resume, and dry-run estimate;
- `down`, `reset` and `component remove`: the env/yes rule;
- `kubeconfig`;
- `run exp.yaml` and `compare --profile`: the created flag.

`tools.run` changes only the subprocess environment. The journal is untouched.

## Open

- Measurements come from one host (darwin-arm64). Linux hosts have not been validated.
- The resource numbers cover bare environments. Footprints with Volcano and Kueue, and with
  real workloads, were not measured by this agent.
- The kwok loopback wrapper depends on kwokctl's `docker create --publish=` argument form, which
  was checked for kwokctl v0.8.0. A future kwokctl that adds a bind option should replace the
  wrapper. Until then, `assert_owns_api_port` warns about non-loopback bindings.
