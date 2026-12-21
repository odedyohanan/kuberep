# Iteration 1 plan: minimal core, project recipes, addons

Status: in progress (2026-12-14). Steps 1-6, 8 and 9 done; step 7 done (7a, 7b); the gaps listed under 7b are closed; removing PKS's own testbed is PKS's call. Target: about two weeks of part-time work. No deadline.

## Direction

KubeREP becomes a **minimal, verified Kubernetes testbed that each project customises**:

- **Core** (small, stable): backends (KWOK, kind, hybrid, existing), lifecycle (`up`, `reset`,
  `down`), safety (isolated kubeconfig, loopback API servers, ownership labels), readiness and
  verification, the trace format and replay, metric provenance.
- **Recipe** (per project, per session): YAML files in the project's own `.kuberep/` folder. A recipe
  extends a shipped profile and changes only what the project needs. An AI agent can write or edit
  it inside a development session; KubeREP validates it before anything is created.
- **Addons**: components that a recipe switches on. Either YAML only (today's `Component` format:
  Kueue, Volcano, KAI, Chaos Mesh) or YAML plus a small Python plugin (a collector, a functional
  check, a stack).

The intended user is a developer who works through an AI agent (Claude Code first). The agent
creates, resets and destroys environments several times a day, and tokens are the main cost. A
prepared, verified environment behind a small CLI saves the agent from rebuilding and debugging the
setup each time. When the agent needs something custom, it writes a recipe instead of a pile of
scripts, and the recipe is reusable in the next session.

The first consumer is the predictive-kubernetes-scheduler research project (PKS). Its Phase A
testbed (KWOK cluster, trace replay, Parquet recording, external Prometheus and Grafana) moves into
KubeREP, so PKS keeps only workload generators, models and evaluation. PKS uses the Python SDK
(`Lab`); agents and people use the CLI. PKS is the first user, not the scope.

### Split of responsibilities with PKS

| Concern | Owner |
|---|---|
| Monte Carlo workload/trace generators, scenarios, models, evaluation | PKS |
| Trace format, trace replay | KubeREP |
| Cluster lifecycle, readiness, verification, cleanup | KubeREP |
| Parquet recording of pod lifecycle and node state | KubeREP (recorder addon) |
| Prometheus + Grafana outside the cluster | KubeREP (observability addon, optional) |

## What already exists (reuse, do not rebuild)

- Declarative YAML for `Profile`, `Topology`, `Component`, `Scenario`, `Trace`, `Experiment`
  (`src/kuberep/config.py`), with strict validation and `kuberep schema`.
- User catalog directories on `KUBEREP_CATALOG_PATH`; later directories override built-in entries
  ([extending.md](../extending.md)).
- Plugin registries for stacks, scenario runners, collectors and functional checks, loaded from entry
  points or `KUBEREP_PLUGINS`.
- Components with install, readiness, functional check and ordered uninstall.

The gaps are small: a project folder is not discovered automatically, a profile cannot extend
another, nothing runs outside the cluster, there is no Parquet output, and there is no single
`verify` command.

## Steps

Each step is small, lands with unit tests, and keeps the existing 300 tests green. Cluster tests run
only where a step touches a live cluster (marked **[cluster]**).

1. **Project catalog discovery.** Load `./.kuberep/` (searching upwards to the repository root)
   after the built-in catalog and `KUBEREP_CATALOG_PATH`, with the same layout and override rules.
   `kuberep catalog` shows where each entry came from (built-in, path, project).
2. **Profile `extends`.** `spec.extends: <profile>` with a defined merge: scalars replace, the
   topology `parameters` map merges, the `components` and `collectors` lists replace, plus
   `add_components` and `add_collectors` for appending. Cycles and unknown parents are errors.
   `kuberep catalog show <profile>` prints the resolved profile.
3. **Project plugins, explicitly listed.** A recipe may list `plugins: [<file under .kuberep/plugins>]`.
   They are imported only when that recipe is used, never by discovery alone, so a cloned repository
   cannot run code just because KubeREP looked at it.
4. **`kuberep verify`.** For a running environment: API reachable, nodes Ready, each component's
   readiness and functional check. One line per check (`PASS`/`FAIL name: reason; fix: <command>`)
   and `--json`. Exit code 0 only when everything passes. **[cluster]** for the end-to-end test.
5. **Recorder addon.** A collector that writes Parquet: pod lifecycle events and node state samples,
   one directory per run, every row tagged with run id and provenance (`observed`, `synthetic`,
   `derived`). Ported from the PKS recorder; `pyarrow` as an optional extra. **[cluster]** smoke test.
6. **Observability addon.** A new component install type `compose`: Prometheus and Grafana in
   Docker Compose, outside the cluster, ports on loopback only, started with `up` and removed with
   `down`, readiness by HTTP check. Ported from the PKS compose setup. **[cluster]** smoke test.
7. **PKS proof.** In the PKS repository: a `.kuberep/` recipe (KWOK, node capacities, recorder,
   observability) and the Phase A smoke test driven through `Lab`. Remove PKS's own testbed code only
   after this passes. (A change in another repository; done in its own branch there.)

   **Blocked on decisions (found 2026-12-20).** PKS replays its trace as *bare pods* that carry
   limits and synthetic CPU/memory usage profiles (KWOK ResourceUsage through annotations).
   KubeREP's workload model submits *batch/v1 Jobs* with requests and a duration only. A recipe alone
   cannot run the PKS smoke test. Options:
   a. Extend KubeREP's workload model: optional `limits`, a `pod` workload kind (bare pods), and a
      `usage` profile that the KWOK backend turns into ResourceUsage. PKS writes its trace in that
      format and calls `Lab.run(..., workload_file=...)`.
   b. Keep PKS's replayer and use KubeREP only for the environment (`Lab.up`, `verify`, `recorder`,
      `observability`, `down`), with PKS pods labelled with the run label so the recorder sees them.
   (b) is a day of work and unblocks PKS now. (a) is the end state named in the plan ("KubeREP owns
   the trace format and replay").

   **Decision (2026-12-20): option (a).** Step 7a design, KubeREP side:
   - `Job.cpu_limit` / `Job.memory_limit` (optional). Requests stay `cpu` / `memory`.
   - `Job.object`: `job` (default, batch/v1 Job) or `pod` (one bare pod, `replicas` must be 1).
     Only the default stack renders bare pods; other stacks reject them with a clear error.
   - `Job.usage`: optional `cpu` and `memory` profiles `{profile: constant|ramp|square, base, peak,
     period_s, on_s}` (CPU in millicores, memory in MiB), the PKS usage model. Rendered as pod
     annotations `usage.kuberep.dev/<cpu|mem>-<field>`; virtual targets only (a note on real ones).
   - KubeREP-owned KWOK config in `catalog/kwok/`: a `kuberep-pod-complete-bare` Stage (bare pods
     complete after the `kuberep.dev/run-duration` annotation, timer from Running, no jitter), a
     ClusterResourceUsage with the CEL usage model, and a Metric exposing
     `kuberep_{pod,node}_{cpu_usage_cores,memory_usage_bytes}` gauges. Loaded with `--config` on
     standalone KWOK and applied on hybrid.
   - Observability scrapes those gauges through the KWOK controller's HTTP service discovery.
   - `kuberep.workloads.usage`: the same functions in Python (`value_at`), tested against the CEL.
   - PKS side: its trace writer emits a BatchWorkload JSON (one `pod` job per trace row) and calls
     `Lab.run(..., workload_file=...)`. Done in a PKS branch.

   **7a result (2026-12-20).** Done as designed, plus `kuberep run --workload-file`. Finding:
   kwokctl passes only Stages from `--config` files to the controller and silently drops
   ClusterResourceUsage and Metric. Standalone KWOK now enables those two CRDs and applies the files
   through the API after create. `tests/integration/test_bare_pods_usage.py` (KWOK, about 1 min):
   three bare pods run their declared 20 s, and their usage gauges reach Prometheus through the
   observability addon. PKS branch `kuberep-workload` adds `pks.workload.kuberep_workload` (trace to
   workload file, with a usage parity test against KubeREP). Left for 7b: the PKS recipe and the
   smoke test through `Lab`, then removing PKS's own testbed code.

   **7b result (2026-12-20).** PKS branch `kuberep-workload`: a `.kuberep/` recipe (profile
   `pks-phase-a` extends `scheduler-large-scale`: the 12-node PKS topology, Kubernetes v1.35.7,
   `workload_sources: [file]`, recorder) and `tests/smoke/test_kuberep_smoke.py` (`make smoke-kuberep`).
   The smoke trace replays through `Lab` and passes the same checks as PKS's own replay test
   (lifecycle, submission lag p99 < 250 ms, running time within 0.5 s, node state): 5 passed in
   99 s. Gaps before PKS can drop its testbed: PKS's scheduler config (client QPS 5000/burst 10000)
   has no KubeREP profile option yet; PKS-specific dataset columns (regime, usage ground truth) come
   from the workload file, not the recorder; observability does not scrape usage gauges on hybrid.

   **Scheduler QPS (2026-12-21).** Closed with a general profile field, `control_plane_args`
   (component -> flags, applied at creation; maps merge through `extends`). KWOK passes them with
   `kwokctl --extra-args`. Flags work here because KubeREP gives the scheduler no config file; PKS
   needed one only because `--config` makes kube-scheduler ignore `--kube-api-qps`. kind and hybrid
   get kubeadm patches for both config versions kind writes (v1beta3 below 1.36, v1beta4 from 1.36;
   kind ignores the one that does not match). The PKS recipe sets 5000/10000 and its smoke test
   checks the running scheduler's flags. Two gaps remain: dataset columns and the hybrid usage scrape.

   **Hybrid usage scrape (2026-12-21).** On hybrid the KWOK controller is a pod on the pod network,
   which the observability containers cannot reach. KubeREP now adds a NodePort Service (32247) for
   it, and Prometheus scrapes the kind node's port, both for kwok-controller's own metrics and for the
   per-node usage gauges found through KWOK's discovery (the pod-IP address it reports is rewritten).
   The API server proxy would also work, but at 5 s intervals with one target per node it would load
   the system under test. One gap remains: the PKS-specific dataset columns.

   **Dataset columns (2026-12-21).** The recorder now writes the workload as submitted
   (`jobs.parquet`, with a `source_<key>` column per `source` key, so PKS's `regime` arrives as
   `source_regime`) and the usage model's true values (`pod_usage.parquet`, plus per-node sums in
   `node_state`), computed at pod age as KWOK does. Dataset schema version 2. The PKS smoke test checks
   the regime, the profiles and the usage values against its own trace and usage model. No gap is left
   before PKS can drop its own testbed; that removal is PKS's decision.
8. **Agent proof.** A fresh Claude Code session in an empty project, given only the agent guide, writes
   a recipe (for example Kueue plus the recorder) and gets it through `validate`, `up`, `verify`,
   one run and `down` without any change to KubeREP code. Record tokens, wall time and failures
   (with `claude -p --output-format json`) as the first baseline.
   **Run 1 (2026-12-20).** The headless CLI was not signed in, so a fresh subagent stood in for it: it
   got only the agent guide (as CLAUDE.md) in an empty project, plus the request "10 virtual nodes,
   record a Parquet dataset of pod placements, reusable recipe `exp-fleet`, up, verify, one seeded
   smoke batch run, report the dataset and pod count, tear down". It succeeded with no change to
   KubeREP: a 7-line recipe (`extends: scheduler-large-scale`, `fleet.count: 10`,
   `add_collectors: [recorder]`), verify green, 5 pods recorded, environment removed. Cost: about 67k
   tokens, 13 tool calls, 107 s. Three of its lookups failed. The guide did not mention `--smoke`,
   `catalog show --kind`, which base profile to choose, or where the dataset is written, and
   `verify` did not check the recorder's `pyarrow` dependency. All five are fixed; see run 2 below.

   **Run 2 (same day, improved guide, fresh project).** Same recipe, every command succeeded the
   first time: 7 tool calls, about 61k tokens, 80 s, 0 failures (run 1: 13 calls, 67k tokens, 107 s,
   3 failures). Most of the token count is the agent's fixed overhead, so the useful signals are
   failures and calls. Its remaining notes led to two more fixes: a child that changes the topology
   no longer inherits the parent's measured memory and startup totals, and the recipe example in the
   guide shows `description`. Not yet measured: the same task *without* KubeREP (the baseline), and
   the headless `claude -p` run with real token accounting, which needs a signed-in CLI.

   **Run 3 (2026-12-21, Haiku 5.5).** Same task as run 2, plus reading the results: pods per node and
   the median pending time. A fresh Haiku subagent with only the agent guide finished it: 11 tool
   calls, about 73k tokens, 95 s, every kuberep command succeeded the first time. Its one failed call
   was outside KubeREP (the prompt wrongly promised pandas; it used pyarrow instead). Its answers
   match the dataset exactly (5 pods, one per node on 5 of 10 nodes, median pending 0.0041 s). Cost
   is close to Opus (run 2: 7 calls, 61k, 80 s), and again mostly fixed overhead. So a small model
   can drive KubeREP and read its datasets. Its notes: collectors cannot be listed with
   `catalog list`, the `--smoke` size is not stated, and the guide does not say which inherited
   fields a child profile drops. Not measured yet: the hypotheses behind this iteration (H1: setup
   and debugging take a large share of a session's tokens; H2: an agent reaches for the CLI
   unprompted; H3: reuse is where KubeREP saves most). They need the inner-loop benchmark: a small
   controller repo, "change X and verify it in a cluster", run twice in a row, with and without
   KubeREP.

   **Inner-loop benchmark, first run (2026-12-21, Haiku 5.5).** `benchmarks/inner-loop`: change the
   example controller and verify it in a cluster, in two sessions, with and without KubeREP.
   Details: `benchmarks/inner-loop/results/2026-12-21-haiku.md`. All four sessions did the task. With
   KubeREP the first task took 117 s instead of 250 s, and the agent also ran the project's
   reconciliation test, but it used about 12% more input tokens. H2 held: the agent used KubeREP
   from CLAUDE.md without being told to. H1 did not hold at this size: the environment was about a
   fifth of the tool text, and most tokens are the agent's fixed overhead. Its cost shows in wall
   time. H3 did not hold: a kind cluster kept running is just as reusable, and the second session
   without KubeREP was the fastest. One run per cell. Next: repeats, a stronger model, and a task
   whose environment is harder than one kind cluster. Building it found and closed a guide gap: the
   guide did not describe `operator-dev`, `kuberep deploy` or `kuberep test`.

   **Repeats and Sonnet (2026-12-21).** Three Haiku runs and two Sonnet 5.5 runs, 20 sessions, all
   correct. Details: `benchmarks/inner-loop/results/2026-12-21-repeats-sonnet.md`. H2 held in 10 of
   10 sessions, and H3 failed in 5 of 5. KubeREP used more input tokens in every run (median +14%,
   range +4% to +52%). It halved Haiku's first-session time (125 s against 250 s), but not Sonnet's,
   which set kind up by hand just as fast. Sonnet used about half of Haiku's tokens in both arms.
   What KubeREP reliably adds is the declared reconciliation test. Tokens follow turns, not the
   environment, so H1 does not hold for a one-kind-cluster task. Next: a task whose environment is
   harder, such as a multi-component stack or a fresh image pull.

   **Kueue task (2026-12-21).** The operator must create Kueue-admitted Jobs, behind the
   TLS-intercepting proxy: 8 sessions, all correct. Details:
   `benchmarks/inner-loop/results/2026-12-21-kueue.md`.
   - The task cost about twice the tokens of the operator task, in both arms.
   - Haiku with KubeREP was faster (236 and 309 s against 405 and 383 s).
   - Sonnet tokens were equal, and Sonnet was slower with KubeREP: the Kueue install waits about
     2 minutes for readiness plus a functional check.
   - Without KubeREP, every session fixed the CA in the kind node by hand.
   - It found a bug: `$KUBECONFIG` set to KubeREP's own env kubeconfig is refused as "the default".

   **Adoption cost (2026-12-21).** A KubeREP arm with no component file, 4 sessions, all correct.
   Details: `benchmarks/inner-loop/results/2026-12-21-adopt.md`.
   - Adopting costs more than either alternative. Sonnet used about twice the tokens of an adopted
     repo, and 3-6 times the time.
   - Three agents wrote the component file, and all three put a file path under `crds:` (it takes
     CRD names). Each paid the 180 s deploy timeout for it.
   - Fixes: fail fast on such entries, a scaffold command, and `DevComponent` in `schema --help`.

   **Fixes and the short guide (2026-12-21, de7a156).** Shipped:
   - the kubeconfig guard fix;
   - `crds:` validation and fail-fast;
   - `kuberep init DIR`;
   - `kuberep agent-guide --for operator`, 24 lines, with the inner loop as one call.

   With the short guide as CLAUDE.md (8 sessions, all correct;
   `benchmarks/inner-loop/results/2026-12-21-lean-guide.md`):
   - Haiku's KubeREP arm used 1.05-1.33M input tokens per run against 1.37-1.55M with no KubeREP,
     and 1.53-2.13M with the full guide. It was also fastest.
   - Sonnet is on par with no KubeREP.
   - The earlier token overhead came from the guide, not from KubeREP.
9. **Agent guide.** `kuberep agent-guide` prints a contract of at most 60 lines: commands, recipe
   format, addons, exit codes. The same text ships as a Claude Code skill and an `AGENTS.md` block.

   **Support levels (2026-12-21).** A profile is supported (`validated`) only with a green
   integration test and a real use (`docs/profiles/README.md`).
   - `operator-dev` and `scheduler-large-scale` are validated, and the guide steers agents to them.
   - `batch-scheduling` stays partially-validated.
   - `gpu-scheduling` drops to experimental, next to `network-research` and `resilience-testing`.
   - `controller-dev` (the same cluster under a second name) is merged into `operator-dev`; asking
     for it names the replacement.
   - No code was removed.

## Done means

- Two different recipes, from two different projects, run end to end: the PKS recipe (step 7) and a
  recipe an agent wrote during a session (step 8).
- Unit tests pass; the cluster tests named above pass on macOS arm64 with Colima.
- The agent guide and `docs/extending.md` describe recipes, addons and project plugins.

## Out of scope for this iteration

- Consequence modelling (pods slowing down on overloaded KWOK nodes). Real consequences come from kind
  mode.
- Warm pools of pre-created environments.
- Addons distributed as pip packages (entry points already work; no packaging work now).
- Codex and Cursor wrappers for the agent guide.
- New profiles. Profile levels follow the support rule in `docs/profiles/README.md`.

## Risks

- **`extends` merge rules become surprising.** Keep them few, document them in one table, and test
  every rule.
- **Compose outside the cluster depends on the Docker runtime.** Probe it in `doctor`; fail before
  creating anything if it is missing.
- **Porting the PKS recorder changes its numbers.** Run one PKS trace through both recorders and
  compare row counts and timings before removing the PKS copy.
- **Scope creep back towards a platform.** Anything not in the steps above goes to the next
  iteration's list, not into this one.
