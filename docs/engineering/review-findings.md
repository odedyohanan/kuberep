# Review findings and their disposition

Three independent reviews ran against KubeREP. Their full reports:

| Review | When | Report |
|---|---|---|
| Architecture review (Agent K) | after the vertical slice, before parallel implementation | [review-architecture.md](review-architecture.md) |
| Security, dependency and licensing review (Agent J) | after all branches were integrated | [review-security.md](review-security.md) |
| Senior code review (Agent K, second pass) | after all branches were integrated | [review-code.md](review-code.md) |
| QA acceptance round 1 (Agent I) | in parallel with implementation | [evidence/agent-i-qa-round1.md](evidence/agent-i-qa-round1.md) |

Policy: fix every critical, high and medium finding before release; fix lows when cheap,
otherwise record them below as known limitations. Each fix was re-verified by unit tests and, where
the behaviour needs a cluster, by the integration or acceptance suites
([validation-evidence.md](validation-evidence.md)).

## Architecture review (K-ARCH)

| ID | Sev | Disposition |
|---|---|---|
| K-ARCH-01 | critical | Fixed (Agent C). `existing` needs `--context` and `--allow-existing`; only a minified kubeconfig with 0600 permissions is stored; components are tracked per owner, and unowned components are never upgraded or removed. |
| K-ARCH-02 | high | Fixed (Agent C). A `Lab`, ephemeral run or `compare --profile` destroys only an environment it created itself. |
| K-ARCH-03 | high | Fixed. Outcomes are `succeeded`, `incomplete`, `failed`, `timeout` and `interrupted`. A stall is never a success unless the scenario declares it (`stall_ok`), and running pods count as progress. Unit-tested (`test_honesty_batch_wait.py`). |
| K-ARCH-04 | high | Fixed. KWOK create, ready, init and delete stage delays are pinned to 0, and completion delay and jitter come from the seeded workload. |
| K-ARCH-05 | high | Fixed. A worker pool submits through the API client with send-time stamps, and the `submission_lag_s` metric is reported. |
| K-ARCH-06 | high | Fixed. Deletions and preemption via `DisruptionTarget` are tracked, `pods_preempted` is reported, and a Job's `podFailurePolicy` ignores disruptions. |
| K-ARCH-07 | high | Fixed. Distributions are censored with a `lower_bound`, pending demand is counted per job (Kueue-safe), metric definitions are the same for every stack, and there is a single client clock domain re-anchored per run. |
| K-ARCH-08 | high | Fixed (Agent C). Lifecycle commands work from the env state without catalog resolution; `existing` environments can be attached again. |
| K-ARCH-09 | high | Fixed. Object names carry a run suffix, cleanup waits (bounded), a re-entrant env lock is held for all state changes, SIGTERM goes through the interrupt path, and a run is refused while objects of an earlier run remain. |
| K-ARCH-10 | high | Fixed. `effective-config.yaml`, `inputs_fingerprint`, image digests, KWOK stage checksums, catalog entry checksums, the git revision and the server version are recorded, and nondeterminism is listed. |
| K-ARCH-11 | medium | Fixed (Agent C). Safety checks are re-applied on attach; subprocesses get an empty fallback `KUBECONFIG`; ownership is checked before a namespace is reused. |
| K-ARCH-12 | medium | Fixed. `validate` checks stacks, collectors, traces and sources; profile scenario lists and workload sources are enforced (K-CODE-14). |
| K-ARCH-13 | medium | Fixed (Agent D). After an in-place switch, `verify_removed` checks the old stack is gone and pods are still admissible; if anything is left, KubeREP falls back to re-creating the environment. |
| K-ARCH-14 | medium | Fixed (Agent C). A `recreate` switch keeps overrides, the Kubernetes version and deployed components. |
| K-ARCH-15 | medium | Fixed. GPU fragmentation is measured against a reference request with CPU/memory co-feasibility; `samples.jsonl` is persisted. |
| K-ARCH-16 | medium | Fixed. The observer start waits for the initial LIST; relists and errors are counted; transitions seen via LIST are excluded from latencies or caveated (K-CODE-03). |
| K-ARCH-17 | medium | Fixed. Comparisons check workload checksum, fingerprint and seed, show one column per run with its status, and list caveats. |
| K-ARCH-18 | medium | Fixed. No raw tracebacks; extension modules load in isolation; destructive commands need an explicit environment. |
| K-ARCH-19 | low | Resolved by integration: `catalog validate` passes and all imported modules exist. |
| K-ARCH-20 | low | Fixed (Agent C). A node-affinity patch keeps system DaemonSets off KWOK nodes; the pod subnet is enlarged above 250 nodes (validated with 300). |
| K-ARCH-21 | low | Mostly fixed: per-run journals, isolated helm/kubectl caches, strict int coercion. Remaining: the Helm values temp file is not deleted (J-SEC-14). |

## Security, dependency and licensing review (J-SEC)

No critical or high findings.

| ID | Sev | Disposition |
|---|---|---|
| J-SEC-01 | medium | Fixed. Topology label, taint and resource keys and values are validated as Kubernetes names, so a crafted experiment cannot pass flags to kubectl. |
| J-SEC-02 | medium | Fixed. `deploy` refuses to overwrite objects not labelled as its own, and needs `--allow-component-install` on an `existing` cluster. |
| J-SEC-03 | low | Fixed. A KWOK apiserver published on a non-loopback address is refused. |
| J-SEC-04 | low | Fixed. When the API is unreachable, `down` checks ownership via container creation time. |
| J-SEC-05 | low | Fixed. Env names are validated on load, including the name inside `state.json`. |
| J-SEC-06 | low | Fixed. Catalog names match a DNS-like pattern; run ids are sanitised. |
| J-SEC-07 | low | Fixed. `KUBEREP_HOME` and env dirs are 0700; KWOK and `existing` kubeconfigs are 0600 (kind writes its own as 0600). |
| J-SEC-08 | low | Partly fixed. The Kueue manifest is verified against a pinned sha256 before it is applied. Helm charts are still pinned by version and images by tag, not digest; image digests are recorded per run. |
| J-SEC-09 | low | Fixed. CI has a read-only token, actions pinned by commit, and kind/kwokctl/helm pinned with verified sha256. |
| J-SEC-10 | low | Fixed. The KWOK Apache-2.0 license text is vendored; notices list the bundled CC BY excerpts and ship in the wheel. |
| J-SEC-11 | low | Accepted. Commits use the maintainer's personal public identity, as intended for the public repository; no work identity appears anywhere. |
| J-SEC-12 | low | Fixed. Diagnostics and kind node logs are redacted; redaction also covers `KUBEREP_HOME` and the user's path prefixes. |
| J-SEC-13 | info | Addressed by K-CODE-07: the env lock covers `reset`, `down`, stack switches and component changes. |
| J-SEC-14 | info | Open (cosmetic). The Helm values temp file is left in the system temp dir; it contains only catalog values, no secrets. |
| J-SEC-15 | info | Accepted. Dependencies use lower bounds only; CI runs the latest compatible versions. A lock file is future work. |
| J-SEC-16 | info | Accepted. Engineering records and the original spec are published deliberately; they contain no sensitive data. |
| J-SEC-17 | info | Documented in [extending.md](../extending.md): user catalogs and plugins are trusted code. |

## Senior code review (K-CODE)

| ID | Sev | Disposition |
|---|---|---|
| K-CODE-01 | high | Fixed. `reset` and stack teardown use `EXPERIMENT_SELECTOR` (owned and not `kuberep.dev/component`), so deployed operators are untouched. |
| K-CODE-02 | high | Fixed. `run EXPERIMENT` honours `--seed`, `--timeout`, `--trace`, `--reset`, `--results` and `--env`; the overrides are recorded in the effective config. |
| K-CODE-03 | medium | Fixed. Bindings first seen on a relist are excluded from pod latency and caveated in queue wait; regression test added. |
| K-CODE-04 | medium | Fixed. Kueue admission times use the run clock domain, and the clock is re-anchored per run. |
| K-CODE-05 | medium | Fixed. All runners return cleanup info. |
| K-CODE-06 | medium | Fixed. The Kueue stack refuses `target=real` when its flavors pin pods to virtual pools. |
| K-CODE-07 | medium | Fixed. A re-entrant env lock covers every state-changing Lab method. |
| K-CODE-08 | medium | Fixed. 96 unit tests cover the result-honesty logic (`tests/unit/test_honesty_*.py`). |
| K-CODE-09 | low | Fixed. Admissions observed via relist are labelled as upper bounds, and watcher errors are logged. |
| K-CODE-10 | low | Fixed. `down` on an `existing` cluster undeploys deployed components first. |
| K-CODE-11 | low | Fixed. No stack is recorded as active while a switch is in progress. |
| K-CODE-12 | low | Fixed. The fingerprint is built from a canonical record (resolved topology, scenario, workload, collectors, backend, server version), identical for the API and the CLI. |
| K-CODE-13 | low | Fixed. `summary.json` includes run details (cleanup, switch checks). |
| K-CODE-14 | low | Fixed. Profile scenario lists and batch workload sources are enforced; `reset_strategy` is limited to what exists. |
| K-CODE-15 | low | Fixed. `Lab.test` passes `component` only where it is declared and keeps going after a failing scenario. |
| K-CODE-16 | low | Fixed. The created and persistent messages are now accurate. |
| K-CODE-17 | low | Mostly fixed: collectors own `events.jsonl` and `nodes.json`, the duplicate events metric is gone, and the help text is fixed. Remaining: three run-suffix helpers with the same output still exist. |
