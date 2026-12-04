# Agent I - QA round 1 (black-box verification)

Scope: product state at `main` commit `1027f42` (foundation + auto-discovery). Tests are derived
from the specification, not the implementation; see `docs/engineering/acceptance-test-plan.md`.
Host: macOS arm64, Docker VM 8 CPU / 15.6 GB shared with five other agents and an unrelated
standalone KWOK cluster. Tool versions as reported by `kuberep doctor`: docker 29.5.2, kubectl
v1.36.3, kind v0.33.0, kwokctl v0.8.0, helm v4.2.3.

Paths below are relative; `$KH` is an isolated `KUBEREP_HOME`, `$FAKE_KC` a fake kubeconfig with a
single fake remote context (`KUBECONFIG=$FAKE_KC` for every command).

## How to run

```bash
uv venv -q -p 3.11 .venv && uv pip install -q -e '.[dev]'
export KUBEREP_EXTRA_CA_FILE=...           # only behind a TLS-intercepting proxy
export KUBEREP_ACCEPT_FOREIGN_CLUSTERS=...  # optional: names of unrelated clusters that must survive
.venv/bin/pytest -m acceptance tests/acceptance -rfEsxX
```

Round-1 cluster runs additionally used `KWOK_KUBE_APISERVER_PORT=<free port>` as a **host
workaround for defect QA-002** (kwokctl option, passed through the environment; no product code
changed). Without it every KWOK environment on this host fails.

## Results

| Module | Ran | Pass | Fail | Skip/xfail | Notes |
|---|---|---|---|---|---|
| A fresh install (`git archive HEAD` -> `uv venv` -> `uv pip install .`) | 50 | 44 | 5 | 1 xfail | install, doctor, list/show, JSON Schema, 22 of 24 invalid-YAML cases pass; fails: QA-004, QA-005, QA-008, QA-009, QA-016; xfail: operator-dev + network-research missing |
| B operator-dev | 1 | 0 | 0 | 2 skip | `operator-dev` profile and `kuberep deploy` not present |
| C large virtual cluster (12 KWOK nodes) | 7 | 6 | 1 | - | real scheduling via API, metrics with provenance, cleanup of run objects, seed reproducibility all **pass**; fail: QA-010; module teardown error: QA-001 |
| D stack comparison | 0 | - | - | 5 skip | `volcano`, `kueue` stacks not present |
| E virtual GPU (gpu-scheduling, hybrid kind+KWOK, default stack) | 4 | 4 | 0 | - | heterogeneous fake GPU nodes; `mixed-gpu-jobs` + `gpu-fragmentation`: allocation + fragmentation metrics, no utilization, pending + placement reported, summary states simulation; hybrid `down` leaves nothing |
| F networking | 0 | - | - | 3 skip, 1 xfail | `network-research` missing |
| G workload replay | 0 | - | - | 3 skip | `kuberep traces` missing (see QA-007) |
| H failure handling | 11 | 9 | 2 | - | missing prerequisites, dead container runtime, failed readiness, timeout + SIGINT (exit 130, summary `interrupted`, objects cleaned), failed component install all **pass**; fails: QA-006, QA-011; teardown errors from QA-001 |
| I environment safety | 12 | 10 | 2 | - | default kubeconfig byte-identical, no contexts added, loopback-only kubeconfig, unrelated namespace/configmaps/PriorityClass survive run+reset - **pass** up to `down`; fails: QA-001, QA-003 |
| J user experience | 4 | 0 | 2 | 2 skip | README empty (QA-012), `kuberep.deploy` missing (QA-013) |

Environmental note: the first run of `test_h_failed_component_installation` failed in
`kind create cluster` ("could not find a log line that matches Reached target Multi-User System")
while three other agents' kind clusters were running on the 16 GB VM; kind cleaned its node and
KubeREP reported a clean error (exit 1, no traceback). The retry passed - not a product defect.
`batch-scheduling` with the default stack was exercised only through that test (up, component
error path, down).

### Manual verification log (selected)

| Command | Result |
|---|---|
| `kuberep up scheduler-large-scale --name c2-i -t fleet.count=3` (with QA-002 workaround) | exit 0 in 11 s, 3 virtual nodes Ready, server v1.36.1 |
| `kuberep run -e c2-i -s homogeneous-batch -p jobs=10 --seed 42` | exit 0 in 29 s; 16 artifact files incl. `summary.json`, `metrics.json` (every metric has provenance + source), `workload.jsonl` (10 jobs), `events.jsonl` (`Scheduled` events from `default-scheduler`), `environment.json`, `dependency-versions.json`; completions/makespan `simulated`, GPU ratio `unavailable` with null value |
| `kuberep run ... --timeout 3 -p jobs=30` | exit 1, summary `status: timeout`, 0 run-labelled objects left (see QA-014 for a metric issue) |
| `kuberep run ... -p jobs=40` + SIGINT after 10 s | exit 130, summary `status: interrupted`, 34 -> 0 run objects |
| `kuberep reset -e c2-i` with user objects in `unrelated-i`, `default`, unlabelled PriorityClass | all survive; `kuberep-workloads` namespace is recreated empty (QA-018) |
| `kuberep stop` / `start` / `status` | stopped -> started, status reflects it |
| `kuberep stack select volcano`, `component install nope`, `run -s mixed-gpu-jobs` on kwok, `-p jobs=0`, `-p jobs` | all exit 2 with actionable messages |
| `kuberep down -y -e c2-i` | **exit 1, all 5 containers left running (QA-001)** |
| no-env commands (`down`, `reset`, `run`, `kubeconfig`, `logs`, `diagnostics`, `stop`, `start`, `stack select`, `compare`) | exit 1 with "no environment selected" + hint |
| `validate` on 24 invalid YAMLs | 22 rejected with exit 2 and a message naming the field; 2 accepted (QA-008, QA-009) |

## Defect list

Severity: critical = breaks a core guarantee / leaves uncontrolled infrastructure; high = core
workflow broken or unsafe in common setups; medium = wrong/misleading behaviour with a workaround;
low = polish / hygiene.

### QA-001 - critical - `kuberep down` cannot destroy KWOK environments; failed `up` orphans clusters
* Reproduction: `kuberep up scheduler-large-scale --name x-i -t fleet.count=3` then `kuberep down -y -e x-i`.
* Evidence: `error: command failed (exit 1): kwokctl --name kuberep-x-i delete cluster --kubeconfig `
  followed by kwokctl `"err":"empty path"`; `docker ps` still lists the 5 `kwok-kuberep-x-i-*`
  containers. The same call is used by the automatic cleanup after a failed `up` ("environment
  creation failed; collecting diagnostics and destroying it"), so every failed KWOK `up` leaves a
  crash-looping cluster behind, and the env stays registered with `status: failed` and can never be
  removed with `kuberep down`. Reproduced 8 times (manual + every KWOK acceptance teardown).
* Expected: cluster destroyed, exit 0, no containers (spec 26, 32.I "failed experiments do not
  leave uncontrolled infrastructure").
* Actual: exit 1, cluster left running. Tests: `test_i_full_lifecycle_*`, all KWOK module teardowns.
  (The acceptance harness removes leaked `-i` clusters with kwokctl directly and still fails the test.)

### QA-002 - high - KWOK backend does not secure a free apiserver host port; `up` hangs 5 min then fails
* Reproduction: with any other kwokctl cluster on the host publishing 32766 (here an unrelated
  one), `kuberep up scheduler-large-scale --name c1-i -t fleet.count=3`.
* Evidence: the new apiserver container gets host port 32766 too, cannot attach to its network
  (`NetworkSettings.Networks == {}`) and crash-loops with "no default routes found"; `kwokctl create
  cluster --wait 5m` still returns rc 0 after 302 s, then the first `kubectl apply` fails and QA-001
  kicks in. With `KWOK_KUBE_APISERVER_PORT=<free port>` the same `up` succeeds in 11 s.
* Expected: pick and reserve a free port (or pass `--kube-apiserver-port`), detect a non-serving
  apiserver quickly, fail with an actionable message.
* Actual: 5-minute hang, generic failure, orphaned cluster. Also note the port is published on
  all interfaces (`HostIp ""` = 0.0.0.0) rather than loopback (medium on its own: the cluster admin
  endpoint is reachable from the LAN).

### QA-003 - high - Same env name in a different `KUBEREP_HOME` breaks the other user's cluster
* Reproduction: home A `kuberep up scheduler-large-scale --name twin-i`; home B (different
  `KUBEREP_HOME`) `kuberep up scheduler-large-scale --name twin-i`.
* Evidence: B's `up` fails, runs its failure cleanup, and afterwards
  `kubectl --kubeconfig <A's kubeconfig> get nodes` fails - A's cluster is broken.
  (Caveat: run with the QA-002 port workaround, so both used the same host port; but container
  and cluster names `kuberep-<env>` are host-global regardless, while state is per `KUBEREP_HOME`.)
  Related: the env name defaults to the profile name, so two users running `kuberep up
  scheduler-large-scale` collide by default.
* Expected: B refuses before touching docker ("cluster kuberep-twin-i exists and is not owned by
  this KUBEREP_HOME") and never deletes containers it did not create.
* Actual: A's environment destroyed/broken. Test: `test_i_same_env_name_in_other_kuberep_home_*`.

### QA-004 - high - Shipped catalog does not validate
* Reproduction: `kuberep catalog validate` (fresh install).
* Evidence: exit 2; `profile batch-scheduling: unknown scheduling stack 'volcano'` (+ kueue, and
  the same for gpu-scheduling).
* Expected: exit 0; spec 16 "Do not advertise a profile as ready unless it has passed its
  required validation". Profiles must not list stacks that are not installed/shipped.
* Actual: profiles advertise volcano/kueue that do not exist. Test: `test_a4_catalog_validate_passes`.

### QA-005 - medium - `up --dry-run` skips checks that `validate` enforces
* Reproduction: `kuberep up scheduler-large-scale --stack volcano --dry-run --name d-i`.
* Expected: exit 2 (validate rejects the same combination: "stack 'volcano' not supported").
* Actual: exit 0, prints the effective profile. Also accepted by dry-run: `-t fleet.count=0`
  (QA-010) and `--kubernetes-version garbage`.

### QA-006 - medium - `kuberep run exp.yaml --scenario other` silently ignores `--scenario` and provisions
* Reproduction: `kuberep run e.yaml --scenario does-not-exist` where e.yaml uses homogeneous-batch.
* Actual: exit 0, creates an environment (cluster) and runs homogeneous-batch. Expected: exit 2
  "use either an experiment file or --scenario". Test: `test_h_run_experiment_yaml_with_conflicting_scenario_flag`.

### QA-007 - medium - `--trace` is advertised but crashes at run time
* Reproduction: `kuberep run -e c2-i -s homogeneous-batch --trace nope`.
* Actual: `status=failed`, `error: ModuleNotFoundError: No module named 'kuberep.traces'`, exit 1,
  artifacts written to `./results` - after the run started. `kuberep doctor` also tells the user
  to use `kuberep traces fetch`, which does not exist.
* Expected: option hidden until implemented, or validated before anything runs (exit 2).

### QA-008 - medium - `workload.source: trace` without `workload.trace` validates OK
* Reproduction: `validate` on an Experiment with `workload: {scenario: homogeneous-batch, source: trace}`.
* Actual: exit 0, `ok: true`. Expected: exit 2 "source trace requires workload.trace".

### QA-009 - low - negative `execution.timeout` accepted
* Reproduction: `validate` with `execution: {timeout: -5}`. Actual exit 0. Expected exit 2.

### QA-010 - low - zero-node topology accepted
* Reproduction: `kuberep up scheduler-large-scale -t fleet.count=0 --dry-run` -> exit 0 (schema
  minimum is 0). A KWOK profile with no nodes cannot run any scenario; should be rejected or
  warned. Test: `test_c_zero_node_topology_is_rejected_or_handled`.

### QA-011 - medium - doctor claims the platform is validated while no profile is
* Reproduction: `kuberep doctor --json` -> `host.platform_validated: true`; every profile shows
  `platforms_validated: []` and `status: experimental`.
* Expected: consistent claim (spec 41 "unvalidated cross-platform compatibility claims").
  Test: `test_h_unsupported_platform_reported`.

### QA-012 - medium - README.md is empty
* Spec 36 / Acceptance J: install, quick start, profiles, troubleshooting. The README walk-through
  cannot be executed. Test: `test_j_readme_exists_and_covers_quick_start`.

### QA-013 - medium - documentation refers to things that do not exist
* `help(kuberep.Lab.deploy)`: "see kuberep.deploy" -> `ModuleNotFoundError: No module named 'kuberep.deploy'`.
* `docs/architecture/overview.md` refers to `docs/extending.md` and `metrics.md` - neither exists.
* doctor hint references `kuberep traces fetch` (QA-007). Test: `test_j_python_deploy_backing_module_exists`.

### QA-014 - low - `jobs_pending_at_end` counts jobs that were never submitted
* Reproduction: `kuberep run -e c2-i -s homogeneous-batch -p jobs=30 --timeout 3`.
* Actual: `jobs_submitted=7`, `jobs_pending_at_end=23` (measured). 23 jobs were never created,
  so they cannot be "pending" in Kubernetes. Expected: separate `jobs_not_submitted`, pending =
  submitted but unbound.

### QA-015 - medium - KWOK env requires `KUBEREP_HOME` inside a docker-shared directory, undiagnosed
* Reproduction (macOS docker VM): `KUBEREP_HOME=<pytest tmp under /var/folders/...> kuberep up scheduler-large-scale ...`.
* Evidence: control-plane containers crash-loop with `read /etc/kubernetes/pki/admin.key: is a
  directory` / `/root/.kube/config: is a directory` (bind-mount sources not visible to the VM
  become empty directories); `up` hangs 5 min, then QA-001.
* Expected: `doctor`/`up` detect an unshared `KUBEREP_HOME` and fail fast with a hint.

### QA-016 - low - `validate --json` emits non-JSON on error
* Reproduction: `kuberep validate bad.yaml --json` -> stdout empty, plain text on stderr.
  Expected `{"ok": false, "problems": [...]}` (spec 25 machine-readable output).
  Test: `test_a5_validate_json_errors_are_machine_readable`.

### QA-017 - low - KubeREP writes kubectl discovery cache into the user's `~/.kube/cache`
* Reproduction: lifecycle with `HOME` pointing at a fake home: after `up`/`run`/`reset`, files
  `~/.kube/cache/discovery/127.0.0.1_<port>/...` appear. `~/.kube/config` itself is byte-identical
  and no context is added (verified). Expected: no writes under the user's `~/.kube` (use
  `KUBECACHEDIR` under `KUBEREP_HOME`).

### QA-018 - low (info) - `reset` empties the whole `kuberep-workloads` namespace
* User-created, unlabelled objects inside the KubeREP workload namespace are deleted by `reset`.
  Consistent with "workload namespace is KubeREP-owned" but should be documented in `reset --help`.

### Status notes (not defects in this worktree, tracked for retest)
* Mandatory first-release profiles `operator-dev` and `network-research` are not in the catalog
  (xfail `test_a3_catalog_contains_mandatory_first_release_profiles`); `volcano`/`kueue` stacks,
  `kuberep deploy`/`test`/`traces` are being implemented by other agents - B, D, F, G are written
  and gated on CLI introspection.

## Claims confirmed (attempted to falsify, held)
* Scheduling decisions are real: `Scheduled` events from `default-scheduler`, pods bound to
  `kwok-fleet-*` nodes; 12-node topology override honoured exactly.
* Metric provenance: every metric has provenance + source; completions/makespan `simulated`;
  unavailable metrics carry `null`; no utilization metric on virtual nodes.
* Seeded workloads are byte-identical across runs (`workload.jsonl`, checksum in `summary.json`).
* Timeout and SIGINT produce non-zero exits, recorded status, and full cleanup of run objects.
* Default kubeconfig untouched (byte-identical, no context) across up/run/reset/down with a fake
  production context; env kubeconfig is isolated under `KUBEREP_HOME` with loopback servers only.
* Existing clusters require `--allow-existing`; an unreachable remote fake fails cleanly.
* Invalid environment names (path traversal, upper case, >32 chars, spaces) rejected with exit 2.
