# Architecture and core-contract review (Agent K, independent)

Scope: the committed core at `ddfc28f` (config, catalog, backends, components, scheduling, workloads,
scenarios, observe, results, compare, lab, cli, safety, state, kube, topology, tools, doctor), read
against `initial-prompt.md` §3, §4, §16–§28, §30, §41, §42, `docs/architecture/overview.md`, ADRs
0001–0006 and `docs/research/integration-facts.md`.

Method: full code read; unit-level execution without clusters (fresh venv, temporary `KUBEREP_HOME`,
fake kubeconfig, fake observer/kube objects). No cluster was created and no kubectl was run.

Commands used as evidence (all cluster-free):

```
kuberep catalog validate                       # exit 2 at HEAD (see K-ARCH-19)
kuberep up batch-scheduling --name ex1 --kubeconfig <fake> --allow-existing --dry-run
kuberep validate <experiment with stack volcano, source none, unknown collector>
kuberep down --env orph --yes                  # env whose profile is not in the catalog
python: BatchRunner.run() with a fake PodObserver/Kube (stall path)
python: Lab(..., kubeconfig=..., allow_existing=True) then Lab.attach(name)
```

## Summary

| id | severity | title |
|---|---|---|
| K-ARCH-01 | critical | `existing` backend: implicit current-context, full credential copy, unowned component install/uninstall |
| K-ARCH-02 | high | Ephemeral labs, experiment runs and `compare --profile` adopt and then destroy persistent environments |
| K-ARCH-03 | high | Batch runner reports `succeeded` when jobs never completed (stall = success; running is treated as stalled) |
| K-ARCH-04 | high | Unseeded KWOK pod-create/pod-ready delays (1–5 s each) make simulated occupancy and completion nondeterministic |
| K-ARCH-05 | high | One `kubectl` subprocess per job: arrival schedule not honoured, submit timestamp biased, scale metrics measure kubectl |
| K-ARCH-06 | high | Observer ignores pod deletion: preempted pods stay "active", no preemption metric, preemption = permanent Job failure |
| K-ARCH-07 | high | Scheduling-metric definitions: censored-job survivorship bias, cross-stack non-equivalence, clock-domain mixing |
| K-ARCH-08 | high | Lifecycle commands depend on catalog resolution; `existing` envs cannot be re-attached; attach drops overrides |
| K-ARCH-09 | high | Cross-run contamination: fixed job names, async cleanup, no env lock, no SIGTERM handling |
| K-ARCH-10 | high | Reproducibility record is incomplete and can disagree with the actual cluster |
| K-ARCH-11 | medium | Safety checks not re-applied on attach; subprocesses inherit `KUBECONFIG`; ownership not checked on namespace reuse |
| K-ARCH-12 | medium | Configuration accepted but silently ignored; `validate` passes unknown stacks/collectors |
| K-ARCH-13 | medium | In-place stack switch never verifies removal of the previous stack |
| K-ARCH-14 | medium | `recreate` switch loses overrides, Kubernetes version and deployed components |
| K-ARCH-15 | medium | GPU fragmentation definition is unstable and ignores co-constraints; raw samples not persisted |
| K-ARCH-16 | medium | Observer start race and watch gaps are not reflected in metric provenance |
| K-ARCH-17 | medium | Comparison fairness check is too weak and the table can silently drop/merge runs |
| K-ARCH-18 | medium | CLI robustness: tracebacks, all-commands coupling to feature modules, implicit env for destructive commands |
| K-ARCH-19 | low | HEAD is internally inconsistent (catalog validate fails, `deploy`/`traces` imported but absent) |
| K-ARCH-20 | low | Hybrid: system DaemonSets land on KWOK nodes; pod-CIDR exhaustion beyond ~256 nodes (unverified) |
| K-ARCH-21 | low | Minor contract/hygiene issues (journal singleton, helm cache, temp files, int truncation) |

---

## Critical

### K-ARCH-01 — `existing` backend operates on an implicit context and on objects it does not own

- **Severity:** critical
- **Location:** `src/kuberep/lab.py:Lab.__init__` (kubeconfig copy), `Lab.up`, `Lab.use_scheduling_stack`;
  `src/kuberep/components/__init__.py:install`, `is_installed`, `uninstall`; `src/kuberep/backends/existing.py`
- **Description:**
  1. `Lab.__init__` copies the user-supplied kubeconfig *verbatim* into `KUBEREP_HOME/envs/<env>/kubeconfig`
     and `Kube` then uses that file's `current-context`. If the user passes their main kubeconfig, KubeREP
     silently targets whatever context was current at that moment, and stores credentials for every other
     cluster in that file too. The copy happens in the constructor, so `kuberep up ... --dry-run` already
     performs it (and overwrites an existing env's kubeconfig if the name matches).
  2. Once attached, component lifecycle has no ownership concept. `install` runs
     `helm upgrade --install <release>` (upgrading a same-named release the user already runs);
     `is_installed` returns `True` for a pre-existing user installation, after which the component is
     recorded in `state.components` as if KubeREP owned it; `uninstall` deletes webhook configurations,
     CRDs (`crd_groups` match → cascading deletion of *all* custom resources of that group cluster-wide) and
     namespaces by catalog name, with `check=False`.
  3. `use_scheduling_stack(..., strategy="recreate")` on an `existing` env calls `down()` and re-inits
     without the kubeconfig, which silently switches to the profile's managed backend.
- **Why it matters:** §26 "Never delete unrelated Kubernetes resources", "Do not automatically operate
  against the user's default Kubernetes context"; §25 "No accidental modification of unrelated clusters";
  ADR 0005; acceptance I.
- **Evidence:** fake kubeconfig with `current-context: prod` (non-loopback) and a second loopback context:
  `kuberep up batch-scheduling --name ex1 --kubeconfig <fake> --allow-existing --dry-run` → file
  `envs/ex1/kubeconfig` is created with `current-context: prod` and both clusters' credentials. Via the SDK,
  `Lab(p, kubeconfig=..., allow_existing=True, topology={"inline": {"pools": []}}).up()` followed by
  `lab.compare(["volcano", "kueue"], ...)` reaches `uninstall(volcano)` → `kubectl delete crd *.volcano.sh`
  on the foreign cluster (code path read; not executed).
- **Expected:** an explicit `--context` is mandatory; only that context is stored (minified, flattened);
  nothing is installed into or removed from a cluster unless KubeREP installed it.
- **Actual:** implicit context, full copy, ownership-free install/uninstall.
- **Fix:**
  - Require `--context` with `--kubeconfig`; store `kubectl config view --minify --flatten --context X`
    output; never copy in `--dry-run` (move all filesystem effects out of `Lab.__init__`).
  - Record per-component ownership in state (`installed_by: kuberep | preexisting`) using a release
    annotation/label check before install (`helm status` / CRD `app.kubernetes.io/managed-by` + a
    `kuberep.dev/owned-by` label KubeREP adds). Refuse `install` when a non-owned release/CRD set exists;
    refuse `uninstall` of anything not owned; never delete CRDs on `existing` at all.
  - Reject `recreate` for `existing`. Default the `existing` capability set to "install nothing" until the
    user explicitly allows component installation (`--allow-component-install`).

---

## High

### K-ARCH-02 — Ephemeral labs and one-shot commands destroy persistent environments they merely adopted

- **Severity:** high
- **Location:** `src/kuberep/lab.py:Lab.__init__`, `Lab.up`, `Lab.__exit__`; `src/kuberep/cli.py:run`
  (experiment path), `compare`; `src/kuberep/backends/kind.py:KindBackend.create`, `destroy`
- **Description:** the environment name defaults to the profile name, and `Lab.__init__` loads any existing
  state with that name. `up()` computes `fresh = not backend.exists()` but `__exit__` calls `down()` for every
  non-persistent lab regardless of `fresh`. Consequences:
  - `with Lab("batch-scheduling") as lab:` in a notebook, after `kuberep up batch-scheduling`, re-uses the
    persistent env and destroys it on exit.
  - `kuberep run exp.yaml` with `execution.keep_environment: false` and no `environment.name` does the same.
  - `kuberep compare --profile P` sets `created = state.status != "ready"`; a *stopped* or *failed*
    persistent env is therefore considered "created" and destroyed after the comparison.
  - `KindBackend.create` adopts any kind cluster named `kuberep-<env>` (`kind export kubeconfig`), even one
    belonging to a different `KUBEREP_HOME` (e.g. the test suite using a temporary home); the ephemeral lab
    then destroys the developer's cluster.
- **Why it matters:** §26 ownership and cleanup boundaries, "Predictable cleanup behavior" (§24).
- **Evidence:** code path; `Lab.__init__` lines loading `EnvState`, `Lab.up` (`fresh` only used on failure),
  `Lab.__exit__`, `cli.compare` `created` computation.
- **Expected:** a lab only destroys what it created; adoption of an existing cluster is explicit.
- **Fix:** persist `persistent: bool` and a random `env_uid` in `state.json`; write the uid into the cluster
  at creation (e.g. ConfigMap `kube-system/kuberep-env` or a kind node label) and verify it before adopting
  or destroying. `__exit__` destroys only when this `Lab` instance created the cluster (`fresh` and not
  persistent). `Lab(profile)` must refuse to attach to a persistent env unless `Lab.attach` is used. In
  `compare --profile`, set `created` from `not backend.exists()` before `up()`.

### K-ARCH-03 — "Stalled" and "still running" are reported as `succeeded`

- **Severity:** high
- **Location:** `src/kuberep/scenarios/batch.py:BatchRunner.run` (completion/stall loop)
- **Description:** the stall detector compares `(name, node, phase)` signatures. Pods that are bound and
  Running while KWOK waits out their declared duration do not change signature, so after `stall_s` seconds
  the loop breaks, appends a note, and leaves `status = "succeeded"`. With shipped defaults this triggers
  routinely: `gpu-fragmentation` (durations 30–60 s, `stall_s` 20), `priority-competition` (60 s, 30),
  `mixed-gpu-jobs` gang deadlocks. A `target=real` run on the `kwok` backend (pods can never be placed)
  also ends as `succeeded` after `stall_s`.
- **Why it matters:** §24 "Do not return fabricated success objects"; §27 completion conditions; §22
  "Completion conditions" per scenario.
- **Evidence:** fake observer returning 4 bound/Running GPU pods, `gpu-fragmentation`, `stall_s=1`:
  `status succeeded error None`, metrics `jobs_started 4, jobs_completed 0`, note
  `stalled: no pod state change for 1s with 4 job(s) not completed`.
- **Expected:** status reflects the scenario's declared completion condition.
- **Fix:** (a) exclude jobs whose pods are all Running and whose expected end (`seen_running + duration`)
  is in the future from stall detection; (b) introduce an explicit outcome taxonomy:
  `succeeded` (completion condition met), `stalled` / `incomplete` (non-success, non-zero CLI exit),
  `timeout`, `failed`; (c) let scenarios declare stall-as-expected (resource-exhaustion) via a
  `completion: stall-ok` field rather than via the runner default; (d) validate parameter-dependent
  capabilities (`target=real` ⇒ `real-containers` and a real schedulable node with matching selector).

### K-ARCH-04 — KWOK create/ready stages add unseeded random delays

- **Severity:** high
- **Location:** `src/kuberep/scheduling/base.py:SchedulingStack.pod_template`;
  vendored `catalog/vendor/kwok-v0.8.0/pod-general-pod-create.yaml`, `pod-general-pod-ready.yaml`
- **Description:** only the `pod-complete` delay/jitter annotations are set. The vendored general
  `pod-create` and `pod-ready` stages default to `durationMilliseconds: 1000`,
  `jitterDurationMilliseconds: 5000`, i.e. a random 1–5 s delay each, drawn from KWOK's unseeded RNG. Every
  virtual pod therefore occupies node resources for `duration + U(1,5) + U(1,5)` s. For 10–30 s jobs this
  is 7–100 % extra occupancy, which changes contention, queue waits and stack rankings run to run.
  `job_completion_s.reason` claims it measures "scheduling+admission delay plus the declared duration",
  which is false.
- **Why it matters:** §4.5 deterministic inputs vs nondeterministic behaviour; §20 "Equivalent workload
  inputs", "Controlled initialization"; §27 provenance.
- **Evidence:** vendored stage YAML; `pod_template` sets only `KWOK_DELAY_ANNOTATION` and
  `KWOK_JITTER_ANNOTATION` for `pod-complete`. Integration facts §b documents the jitter rule.
- **Fix:** set `pod-create.../delay`, `pod-create.../jitter-delay`, `pod-ready.../delay`,
  `pod-ready.../jitter-delay` to explicit values (default `0ms`, or a seeded per-pod value written into the
  annotation and into `workload.jsonl`); record the stage files' checksums and the annotation policy in
  `dependency-versions.json`; correct the metric reason text.

### K-ARCH-05 — Submission path cannot honour arrival schedules and biases timestamps

- **Severity:** high
- **Location:** `src/kuberep/scenarios/batch.py:BatchRunner.run` (submission loop);
  `src/kuberep/kube.py:Kube.apply_objects`
- **Description:** each job is submitted by spawning `kubectl apply -f -` serially (typically
  0.15–0.5 s per call). `submits[job.id] = time.time()` is taken *after* the subprocess exits. Effects:
  (a) `all-at-once`/`burst` arrivals become a ramp (200 jobs ≈ 30–100 s; the 5000-job maximum ≈ 25+ min);
  (b) `placement_span_s` and any throughput figure on `scheduler-large-scale` measure kubectl spawn rate;
  (c) the submit timestamp is late by kubectl teardown, so `queue_wait_s` is under-reported and can be
  ≤ 0 for fast placements; (d) arrival drift (actual − planned) is not reported as a metric.
- **Why it matters:** §20 "Equivalent workload arrival schedule"; §22 scalability scenarios; §41 "Speculative
  scalability claims".
- **Fix:** submit through the Python client (`create_namespaced_job` / dynamic client), take the submit
  timestamp immediately before the request and record the server-acknowledged time after it; use a small
  worker pool for same-instant arrivals; emit `submission_lag_s` (distribution of actual − planned) with a
  configurable threshold that marks the run `degraded` when exceeded.

### K-ARCH-06 — Pod deletion and preemption are invisible to the observer

- **Severity:** high
- **Location:** `src/kuberep/observe/pods.py:PodObserver._update` (`deleted` argument unused);
  `src/kuberep/observe/scheduling.py:per_job`, `gpu_metrics`; `src/kuberep/scheduling/default.py`
  (`backoffLimit: 0`)
- **Description:** DELETED events are applied like updates and the record keeps its last phase (usually
  `Running`) with `seen_finished = None`. A preempted pod therefore counts as an active GPU/CPU allocation
  for the rest of the run, its job shows `running`, and the completion loop waits until stall
  (→ K-ARCH-03). With `backoffLimit: 0` a preempted pod fails the Job permanently, so the
  `priority-competition` scenario ("preemption where supported") measures job failures, not preemption.
  No `preemptions` metric exists although §27 lists preemption events.
- **Fix:** record `seen_deleted` and `deletion_reason` (DisruptionTarget condition / `Preempted` event),
  treat deleted pods as inactive in snapshots, count `pods_preempted` (measured, from DisruptionTarget
  condition or scheduler `Preempted` events). Render Jobs with `podFailurePolicy` ignoring
  `DisruptionTarget` (so preempted pods are replaced) or document the chosen semantics in `SEMANTICS`.

### K-ARCH-07 — Scheduling metric definitions are biased and not equivalent across stacks

- **Severity:** high
- **Location:** `src/kuberep/observe/scheduling.py:per_job`, `compute`, `gpu_metrics`;
  `src/kuberep/scheduling/base.py:JobTimes`; `src/kuberep/observe/pods.py:now`
- **Description:**
  1. *Censoring/survivorship:* `queue_wait_s` and `job_completion_s` distributions include only jobs that
     started/completed. A stack that leaves the hardest jobs pending (e.g. gang-blocked) shows a *better*
     p50/p95. `samples` counts differ per stack but the table does not flag it.
  2. *Cross-stack equivalence:* pending demand is measured as Pending pods. Kueue holds suspended Jobs with
     no pods, so `stranded`, `gpu_fragmentation_mean_while_pending` and `unschedulable_reasons` silently see
     zero demand under Kueue and non-zero under default/Volcano — comparisons of these metrics are not
     like-for-like, while `compare.report` asserts "Metric definitions are identical across stacks".
  3. *Clock domains:* `JobTimes.admitted` is documented as epoch seconds from stack status
     (`lastTransitionTime`, server clock, truncated to 1 s) and is subtracted from a client wall-clock
     submit time. The kind/kwok API server runs in a container VM whose clock can drift from the host; the
     truncation alone biases `admission_wait_s` by up to −1 s (it can be negative). The observer docstring
     says "monotonic-anchored" but uses `time.time()` (NTP steps leak into latencies).
- **Why it matters:** §27 "Never compare incompatible metric definitions without explicit explanation";
  §20 "Consistent metric definitions".
- **Fix:** report censored counts beside every distribution (`censored: k`, plus a lower-bound variant
  using end-of-observation for unstarted jobs); define "pending demand" at the canonical-job level (job
  submitted and not fully bound, independent of whether pods exist) and compute fragmentation/stranded
  against that; obtain admission time client-side by watching the stack's admission object (Workload /
  PodGroup) with the same clock as `submit`, keeping server timestamps only as a cross-check; anchor all
  client times to one `time.monotonic()` origin plus a single wall-clock offset recorded in the artifact.

### K-ARCH-08 — Lifecycle operations require the catalog to still resolve; `existing` envs cannot be re-attached

- **Severity:** high
- **Location:** `src/kuberep/cli.py:_lab`; `src/kuberep/lab.py:Lab.attach`, `Lab.__init__`;
  `src/kuberep/backends/base.py:Backend.__init__`
- **Description:** every env command (`down`, `stop`, `reset`, `status`, `kubeconfig`, `logs`) goes through
  `Lab.attach`, which re-resolves the profile from the *current* catalog, re-validates components and stacks,
  and rebuilds the backend from the *profile's* backend — ignoring `state.backend`, the original profile
  overrides and any `kubernetes_version` override. Results:
  - an env created from a custom catalog (`KUBEREP_CATALOG_PATH`) cannot be destroyed from a shell without
    that variable, or after the profile changes; the cluster is orphaned;
  - every `existing` env fails to attach (`cluster_name` is `existing-<env>` and the profile backend is a
    managed one → `SafetyError`), so it can be neither reset nor forgotten via the CLI;
  - re-attached labs use the catalog profile, not the one the env was built with.
- **Evidence:** state with `profile: my-custom-profile` → `kuberep down --env orph --yes` →
  `error: unknown profile 'my-custom-profile'` (exit 2). SDK: `Lab(..., kubeconfig=..., allow_existing=True)`,
  save, `Lab.attach("ex2")` → `SafetyError cluster name 'existing-ex2' lacks the 'kuberep-' prefix`.
- **Fix:** split "environment handle" from "profile": `down/stop/start/status/kubeconfig/reset` must work
  from `state.json` alone (backend name, cluster name, kubeconfig, uid). Persist the full effective profile
  (already in `state.effective_profile`) and rebuild from it on attach instead of the catalog; persist
  `kubernetes_version`, overrides and backend; warn when the catalog version of the profile differs.

### K-ARCH-09 — Runs contaminate each other

- **Severity:** high
- **Location:** `src/kuberep/workloads/synthetic.py:generate` (job ids `job-0000…`);
  `src/kuberep/scenarios/base.py:ScenarioRunner.cleanup`; `src/kuberep/lab.py:Lab.run`; `src/kuberep/state.py`
- **Description:**
  - Kubernetes object names equal canonical job ids, identical across runs. A residue Job from an
    interrupted run (SIGTERM, closed terminal, crash — only `KeyboardInterrupt` is handled) makes the next
    `kubectl apply` hit the immutable `spec.template` (run label differs) → the next run fails.
  - Cleanup deletes with `--wait=false --cascade=background`; KWOK deletes pods via a stage with 1 s delay,
    and GC is asynchronous, so the next run can start while previous pods still hold node capacity.
    `Lab.run` defaults to `reset_before_run=False` and `kuberep run --scenario` has no `--reset`.
  - No per-environment lock: two concurrent `kuberep run` processes share namespace and job names; state
    writes are last-writer-wins.
  - `collect_events` reads the whole namespace, so `kubernetes_events` (labelled *measured*) includes events
    from earlier runs (events live ~1 h).
- **Why it matters:** §20 "Preventing previous experimental state from contaminating results"; §26.
- **Fix:** name objects `<job-id>-<run-suffix>` (keep the canonical id in a label); after cleanup wait until
  no run-labelled pods remain (bounded, and record `cleanup_seconds` / failure as a limitation); before a
  run, refuse to start if any `kuberep.dev/run` objects of another run exist (offer `--reset`); add an
  exclusive file lock per env (`fcntl` on `envs/<env>/lock`); install a SIGTERM handler that converts to
  the interrupt path; filter events by `regarding` objects of this run and by time window.

### K-ARCH-10 — The reproducibility record is incomplete and can contradict the cluster

- **Severity:** high
- **Location:** `src/kuberep/lab.py:Lab.up`, `Lab._write_context_artifacts`, `Lab.run_experiment`;
  `src/kuberep/backends/kind.py`, `kwok.py`, `hybrid.py:apply_topology`; `src/kuberep/catalog/__init__.py`
- **Description:** compared with §4.5/§28:
  - `effective-config.yaml` is not effective: for SDK/CLI runs it contains the catalog profile and the
    topology *reference* (not the resolved pools/overrides), no timeout, no smoke flag, no
    `--kubernetes-version`; for experiment runs it is the raw `Experiment` input.
  - Topology drift: re-running `up` with different topology parameters on an existing env re-applies Node
    objects with `kubectl apply`, but the API server ignores `status` on Node update (capacity/allocatable
    unchanged) and surplus nodes are never deleted — while `state.effective_profile` and `topology.yaml` are
    overwritten with the *requested* topology. The recorded topology then disagrees with reality.
  - Not recorded: kind node image digest; vendored KWOK version and stage-file checksums; actual running
    image digests of components (only catalog `images`); workload images (`pause:3.10`, `busybox:1.36`,
    tag-only); catalog source and checksum of each used entry (a user catalog dir can silently shadow a
    built-in entry by name); KubeREP git revision/dirty flag; the 1 s GPU samples behind derived metrics;
    an explicit list of nondeterministic factors (KWOK jitter, watch delay, submission lag). When the seed
    is omitted, seed 0 is used implicitly.
- **Fix:** write a resolved `effective-config.yaml` (profile after overrides, resolved topology, scenario
  params after defaults/smoke, timeout, stack, strategy, k8s version, seed actually used); after
  `apply_topology` verify node inventory against the topology and fail on mismatch (delete-and-recreate
  virtual nodes on change, or require `recreate`); write `nodes.json` for every run (not only batch);
  record image digests from `kubectl get pods -o jsonpath` of component namespaces, kind node image, KWOK
  stage checksums, catalog entry source+sha256, and `samples.jsonl`; add a `nondeterminism` section.

---

## Medium

### K-ARCH-11 — Safety checks are one-shot

- **Location:** `src/kuberep/lab.py:Lab.kube`, `Lab.attach`; `src/kuberep/kube.py:Kube.__init__`;
  `src/kuberep/tools.py:run`; `src/kuberep/lab.py:Lab.reset`; `src/kuberep/kube.py:ensure_namespace`
- **Description:** `assert_local_cluster` runs only inside `up()`/`create()`. Attached labs (all CLI
  commands) build `Kube` with only `assert_isolated_kubeconfig`; a replaced/edited env kubeconfig is used
  as-is by `reset`, `component remove`, `stack select`. Every subprocess inherits the caller's
  `KUBECONFIG`; today all calls pass `--kubeconfig`, but any future call (or feature module) that forgets it
  silently hits the user's current context. `ensure_namespace` accepts 409 without checking the owned
  label, and `reset` deletes `kuberep-workloads` unconditionally.
- **Fix:** for managed envs, assert loopback **and** the env uid (K-ARCH-02) in `Kube` construction; in
  `tools.run` set `KUBECONFIG` to the env kubeconfig (or to an empty, non-existent path) for every
  subprocess; verify the owned label before deleting or re-using a namespace.

### K-ARCH-12 — Configuration that is accepted but ignored

- **Location:** `src/kuberep/config.py` (ProfileSpec, Experiment); `src/kuberep/cli.py:validate`;
  `src/kuberep/scenarios/batch.py:build_workload`
- **Description:** never read: `ProfileSpec.collectors`, `reset_strategy`, `workload_sources`,
  `resources`; `Experiment.observability.collectors`; real-pool `cpu/memory/gpus/extended_resources`
  (summarized as "not enforced" but accepted). `workload.source: none` silently generates a synthetic
  workload; `source: file` is unusable because the needed `file` parameter is rejected by
  `resolve_parameters`. `kuberep validate` returns `ok: true` for `stack: volcano` (not registered),
  `source: none` and collector `prometheus-made-up` (reproduced). There is no metrics-collector abstraction
  although §27 requires one and profiles declare collectors.
- **Fix:** validate every field against registries (stacks via `get_stack`, collectors via a collector
  registry, sources via a source registry) in `validate`/`Lab.__init__`; reject fields that are not
  implemented (or mark them `x-planned` in the schema and error when set); add a minimal `Collector`
  protocol (`start(ctx)`, `stop() -> raw files + metrics`) and make the pod observer/events the first two.

### K-ARCH-13 — In-place switching does not prove the old stack is gone

- **Location:** `src/kuberep/lab.py:use_scheduling_stack`; `src/kuberep/components/__init__.py:uninstall`
- **Description:** every removal step uses `check=False` and `--wait=false`; nothing verifies that webhook
  configurations, CRDs, namespaces and scheduler deployments are gone. A leftover Kueue pod webhook
  (`failurePolicy: Fail`) or Volcano webhook breaks or alters the next stack; leftover CRs with finalizers
  block CRD deletion silently. Integration facts §c/§d document exactly these failure modes.
- **Fix:** add `verify_removed(kube, comp)` (no webhook configs, CRDs, namespaces, deployments of the
  component remain; no pods with the stack's `schedulerName`) and fail the switch — or fall back to
  `recreate` — when it does not hold; record the contamination check in result metadata.

### K-ARCH-14 — `recreate` is not a faithful re-creation

- **Location:** `src/kuberep/lab.py:use_scheduling_stack` (`self.__init__(...)` call)
- **Description:** re-init passes only profile name, topology and results dir: profile overrides,
  `kubernetes_version`, `existing` kubeconfig and `state.deployed` components are lost; the recreated
  cluster may run a different Kubernetes version than the first stack's run in the same comparison.
- **Fix:** rebuild from the persisted environment spec (K-ARCH-08) and redeploy recorded `deployed`
  components (or refuse `recreate` when any are present); compare server versions before/after and fail on
  mismatch.

### K-ARCH-15 — GPU fragmentation definition

- **Location:** `src/kuberep/observe/scheduling.py:_gpu_snapshot`, `gpu_metrics`
- **Description:** fragmentation is reported at the single peak-allocation sample (first max on ties),
  where free capacity is minimal and the ratio swings between 0 and 1 on one GPU. Free GPUs are counted
  without CPU/memory co-feasibility (a node with free GPUs but no CPU is "free"). Pending GPU size uses a
  hard-coded `nvidia.com/gpu` while nodes use per-pool `gpu_resource`. With no GPU nodes the metric is
  named `gpu_allocation_ratio`, otherwise `gpu_allocation_ratio_peak`, so comparison rows go missing. The
  samples are not written to artifacts, so the derived numbers cannot be recomputed.
- **Fix:** define fragmentation against an explicit reference request (configurable, default: smallest
  pending canonical GPU job, à la "GPUs unusable by the target workload distribution"), require CPU/memory
  feasibility for a GPU to count as usable, report the time-weighted mean while demand is pending plus the
  value at peak, use the pool's resource name, keep metric names stable, persist `samples.jsonl`.

### K-ARCH-16 — Observer start race and gap provenance

- **Location:** `src/kuberep/observe/pods.py:PodObserver.start`, `_run`
- **Description:** `start()` returns before the initial LIST completes, so the first submissions can race
  the watch; pods first seen by a LIST (initial or after a 410/exception) get `seen_created = seen_bound =
  list time` (latency 0, or inflated transitions). Watch errors are appended to notes, but the affected
  metrics remain `measured` with no caveat.
- **Fix:** `start()` blocks until the first LIST+WATCH is established (an `Event`); mark records observed
  via LIST as `observed_via: list` and exclude them from latency distributions (count them); if
  `errors` is non-empty, attach a caveat to every watch-derived metric (or downgrade to `estimated`).

### K-ARCH-17 — Comparison fairness

- **Location:** `src/kuberep/compare.py:Comparison.comparable_inputs`, `table`, `report`
- **Description:** only workload checksum and seed are compared (docstring says topology too). Not checked:
  resolved topology/node inventory, scenario parameters (`target`, `time_scale`, `stall_s`), Kubernetes
  version, switch strategy. Two runs with the same stack overwrite each other's column (`row[r.stack]`).
  Failed/stalled/timeout runs are tabulated beside successful ones without a marker. `export` writes
  absolute directories unredacted.
- **Fix:** compare a single `inputs_fingerprint` (hash of resolved effective config minus stack); key
  columns by run id with the stack as header text; show status in the header and mark non-successful
  columns; redact paths; replace the "identical definitions" sentence with per-metric caveats
  (see K-ARCH-07).

### K-ARCH-18 — CLI robustness and ergonomics

- **Location:** `src/kuberep/cli.py` (`main`, `_load_cli_extensions`, `down`, `run`, `compare`);
  `src/kuberep/state.py:resolve_env`
- **Description:** only `KubeREPError` is mapped to exit codes; `ApiException`, urllib3 connection errors
  (e.g. `kuberep reset` on a stopped env) and `ModuleNotFoundError` surface as raw tracebacks.
  `_load_cli_extensions` imports every `cli_*` module at import time, so one broken feature module disables
  *all* commands including `down` and `doctor`. Destructive commands resolve the env implicitly (single env
  or "current" marker); `down` skips confirmation when stdin is not a TTY. `run --scenario` defaults to an
  implicit seed 0 while `compare` defaults to 42.
- **Fix:** wrap unknown exceptions as `KubeREPError` with a hint (keep `--verbose` traceback); load
  extensions lazily and isolate failures (warn, continue); require `--env` (or `--yes`) for `down`/`reset`/
  `component remove` when more than one env exists or the env is `existing`; make the seed explicit
  (generate one, print it, record it).

---

## Low

### K-ARCH-19 — HEAD inconsistencies that block a coherent slice

- `kuberep catalog validate` exits 2 at HEAD (profiles reference unregistered stacks `volcano`, `kueue`).
- `Lab.deploy` imports `kuberep.deploy` and the batch runner imports `kuberep.traces`; neither exists, while
  every profile advertises `workload_sources: [synthetic, trace]`. The failure is caught and reported as
  `failed` (good), but the catalog advertises it.
- Mandatory first-release profiles `operator-dev` and a basic `network-research` are absent; there are no
  tests and the `components/` catalog directory is empty. Fine for a work-in-progress core, but CI should
  run `catalog validate` and refuse "validated" status for any entry whose dependencies are missing.

### K-ARCH-20 — Hybrid backend side effects (verify)

- kindnet and kube-proxy DaemonSets tolerate all taints, so every KWOK node gets two fake system pods
  (consuming `pods` slots and some CPU/memory, and doubling pod count on large fleets). Integration facts
  flag this as unverified.
- kind allocates a /24 pod CIDR per node from 10.244.0.0/16; hybrid fleets beyond ~256 virtual nodes may
  hit `CIDRNotAvailable` (unverified; `NodePool.count` allows 5000).
- Fix: patch the DaemonSets with a node affinity `kuberep.dev/node-kind NotIn [virtual]` after creation,
  or document and account for it; test a 300-node hybrid fleet and set `podSubnet`/`node-cidr-mask-size`
  in the kind config if needed.

### K-ARCH-21 — Hygiene

- `tools._journal` is a module-level singleton: two `Lab` objects (or threads) in one process interleave
  journals. Make the journal a per-lab object passed to `Kube`.
- Helm values temp files are never deleted; Helm repo cache/config are the user's global ones (integration
  facts recommend isolated `--repository-config/--repository-cache`).
- `resolve_parameters` coerces `int(3.7)` → 3 silently and leaves non-string bools uncoerced.
- `Lab.__init__` performs filesystem side effects (kubeconfig copy); constructors should be pure.

---

## Things that are right and should be kept

- **Explicit capability model checked before provisioning** (`backend_capabilities`, scenario/component
  `requires_capabilities`, `CapabilityError`). Extend it, do not replace it (K-ARCH-03d, K-ARCH-12).
- **Stacks as layered compositions with `semantic_notes` and `SEMANTICS`** (ADR 0003). This is the right
  answer to §41 "universal abstraction hiding scheduler semantics".
- **`Metric` with mandatory provenance and `unavailable(reason)`**; GPU numbers labelled derived and "NOT
  utilization"; completion labelled simulated on KWOK.
- **kwokctl isolation**: `--kubeconfig ""`, `KWOK_WORKDIR` per env, before/after checksum of default
  kubeconfig files. Per-env kubeconfig, `kuberep-` cluster prefix, `--kubeconfig` on every kubectl/helm call.
- **`jitter == delay` for pod-complete** — correct reading of KWOK's delay rule; apply the same to the other
  stages (K-ARCH-04).
- **Deterministic seeded generator + workload checksum + `workload.jsonl`**, and comparisons that refuse to
  hide checksum mismatches.
- **Failure handling on fresh `up`**: diagnostics then destroy; runs always clean up in `finally`, collect
  diagnostics on non-success, and re-raise `KeyboardInterrupt`; unknown exceptions become `failed`, never
  `succeeded` (except the stall path, K-ARCH-03).
- **Command journal (`commands.jsonl`) with home-directory redaction** — strong transparency feature.
- **Events read as raw JSON** to survive legacy events; server-side timestamps kept beside client times.
- **Small dependency set and strict pydantic models with JSON Schema** (§30); readiness that goes beyond
  "helm succeeded" (deployments, CRDs, webhook endpoints, functional check with retries).
