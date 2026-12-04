# KubeREP final engineering report

KubeREP (Kubernetes Reproducible Experimentation Platform) is a Python CLI and SDK. It creates local
Kubernetes environments for experiments, deploys scheduling stacks and fault tools, runs seeded
scenarios, and writes result directories that record how they were produced. This report follows
section 43 of the specification ([initial-prompt.md](../../initial-prompt.md)). The detailed
evidence lives in the pages it links to.

## 1. Delivered functionality

All items below are implemented and ran on a real cluster on the validation host (macOS arm64 with
Colima), unless marked otherwise.

- **Environments.** `kuberep up/down/stop/start/status/reset` on four backends:
  - `kind`: real nodes.
  - `kwok`: a kwokctl standalone cluster of virtual nodes.
  - `hybrid`: a kind control plane plus in-cluster KWOK virtual nodes.
  - `existing`: attach to a cluster you own; attach-only by default.

  Every environment has an isolated kubeconfig. API servers listen on loopback only. Ownership
  markers are checked before anything is deleted, and KubeREP refuses to act on foreign clusters.
- **Catalog.** Profiles, topologies, scenarios, workloads, scheduling stacks, traces and
  components are versioned YAML. `kuberep catalog list/show/validate` and `kuberep schema` export
  JSON Schemas. User catalog directories and plugins (stacks, runners, collectors) are loaded from
  entry points or `KUBEREP_PLUGINS`.
- **Capability checks** run before any cluster is created or any run starts: profile × scenario ×
  stack × backend × topology.
- **Scheduling stacks:**
  - default kube-scheduler;
  - Volcano 1.16;
  - Kueue 0.21, with its manifest verified by sha256;
  - KAI 0.19 (optional, experimental).

  Stacks can be switched in place. A switch proves the old stack is gone, and otherwise falls back
  to recreating the environment.
- **Workloads.** A seeded generator supports fixed, Poisson and burst arrivals, size and GPU
  distributions, and priorities. Trace replay uses 3 bundled samples and 4 remote datasets, which
  are fetched, checksummed and normalized.
- **Scenarios:**
  - batch and GPU scheduling (homogeneous batch, burst, mixed sizes, priority competition,
    resource exhaustion, GPU fragmentation, mixed GPU jobs, trace replay);
  - network (client/server, microservice chain and fan-out, cross-node, Chaos Mesh latency
    injection);
  - resilience (pod kill, service outage);
  - operator and controller development (reconciliation latency, self-heal, controller restart).
- **Operator workflow.** `kuberep deploy DIR` builds the image, loads it into kind, applies the
  manifests and waits; deployments are recorded with image ID and manifest checksum.
  `kuberep test` runs the operator scenarios. `kuberep logs` and `kuberep diagnostics` collect what
  you need for debugging; diagnostics now include deployed controllers' logs. An example operator
  ships in `examples/operator/`.
- **Results.** Every metric carries provenance (measured, simulated, derived, or upper bound) and
  censoring. Five outcomes are distinguished: succeeded, incomplete, failed, timeout and
  interrupted. Each run directory holds `effective-config.yaml`, an inputs fingerprint, image
  digests, dependency versions, the commands executed, pod timelines and events. `kuberep compare`
  refuses or caveats comparisons whose inputs differ.
- **Python SDK.** `Lab` is a context manager with the same operations as the CLI. A pytest plugin
  provides the `kuberep_lab` fixture.
- **Documentation:**
  - README;
  - backends, scheduling stacks, traces, extending, troubleshooting and resource requirements;
  - metric definitions;
  - six ADRs;
  - one page per profile.
- **CI.** The GitHub Actions workflow runs ruff, catalog validation and unit tests on Ubuntu and
  macOS. Integration tests run on manual dispatch. Actions are pinned by commit, and tool
  binaries are verified by sha256.

## 2. Environment catalog

| Profile | Implementation | Validation | Components | Scenarios | Tested platform | Known limitations |
|---|---|---|---|---|---|---|
| operator-dev | complete | validated (integration 3/3, acceptance B) | none; your operator via `kuberep deploy` | controller-reconciliation, controller-restart-recovery | darwin-arm64, Colima, kind v0.33.0 | single node; no registry (`kind load`); a redeploy does not prune objects dropped from the manifests |
| controller-dev | complete | validated (recorded session) | none | as operator-dev | same | as operator-dev |
| scheduler-large-scale | complete | validated (50/200 nodes, acceptance C) | none | scale-arrivals, homogeneous-batch, batch-burst, resource-exhaustion, priority-competition, trace-replay | darwin-arm64 | no real containers; runtimes simulated |
| batch-scheduling | complete | partially validated (default/Volcano/Kueue compare, in-place switching) | Volcano 1.16, Kueue 0.21 | batch-burst, homogeneous-batch, mixed-job-sizes, priority-competition, resource-exhaustion, trace-replay | darwin-arm64, k8s 1.37 | k8s 1.37 is outside Volcano 1.16's published support range; Kueue quota is per pool, not per node |
| gpu-scheduling | complete | partially validated (4-stack GPU comparison) | Volcano, Kueue, KAI (optional) | mixed-gpu-jobs, gpu-fragmentation, batch-burst, trace-replay | darwin-arm64, k8s 1.37 | virtual GPUs only (no device plugin, MIG or sharing); KAI consolidation can evict running pods |
| network-research | complete | validated (integration 3/3 incl. cross-node, acceptance F) | Chaos Mesh 2.8.9 (optional) | client-server, microservice-chain, microservice-fanout, cross-node, latency-injection | darwin-arm64 | laptop network stack, not data-centre networking; 3-node memory not measured |
| resilience-testing | complete | validated (pod-kill, scale-to-zero recovery) | none | pod-kill-recovery, service-outage-recovery | darwin-arm64 | single deterministic faults only |

Source of truth: [implementation-status.md](implementation-status.md) and `docs/profiles/`.

## 3. Dependency and reuse report

**Directly integrated** (runtime or optional integration, each invoked through its own CLI, chart
or API):

| Project | Role |
|---|---|
| kind v0.33 | real clusters |
| KWOK / kwokctl v0.8.0 | virtual nodes and pod lifecycle; manifests and "general" stages are vendored with their Apache-2.0 license |
| Kubernetes Python client | API access |
| kubectl, Helm 4 | applying upstream manifests and charts |
| Volcano 1.16, Kueue 0.21, KAI 0.19 | scheduling stacks |
| Chaos Mesh 2.8.9 | network and pod fault injection |
| fortio | HTTP/gRPC load, parsed from its JSON output |
| pydantic v2, Typer, PyYAML | configuration, CLI and serialization |
| pytest | the test harness and the shipped fixture |

**Reused implementation.**
- KWOK stage YAMLs and node templates, vendored with notice.
- Excerpts of public traces under CC BY (listed in `THIRD_PARTY_NOTICES.md`).

No source code was copied from MIT or Apache projects. Their patterns were re-implemented: the
KWOK node renderer of k8s-gpu-scheduler-benchmark and knavigator's virtual-node types.

**Architectural references** (design only):
- testcontainers-python and podsmith: lifecycle and context-manager ergonomics.
- kubernetes-sigs/e2e-framework and pytest-kubernetes: provider and fixture shape.
- ClusterLoader2: measurement definitions.
- SimKube: record/replay split and trace format.
- k8s-gpu-scheduler-lab: fragmentation definitions and explicit per-integration verification
  flags.
- IBM ado, EnOSlib, Kiso, CODEF and iDynamics: experiment layout.

See [rejected-and-references.md](../research/rejected-and-references.md).

**Rejected or deferred:**

| Project | Decision | Reason |
|---|---|---|
| ClusterLoader2 | rejected | no releases |
| k6 | rejected | AGPL-3.0 |
| Locust | rejected | not needed |
| Tilt / Skaffold | rejected | inner-loop tools |
| EnOSlib / Kiso | rejected | GPL-3.0, remote testbeds |
| iDynamics | rejected | no license |
| podsmith | rejected | alpha |
| kube-scheduler-simulator | rejected as required component | stale web UI |
| SimKube | deferred | amd64-only images, Rust build, cert-manager |
| Containerlab | deferred | Linux-only |
| kube-burner | integrated optionally in design, not shipped | binary not available on the validation host |

**Newly implemented** (no suitable reusable component existed):
- the environment lifecycle and safety model across four backends;
- the profile/capability catalog;
- the scheduling-stack adapter interface with verified in-place switching;
- the seeded workload generator and trace normalizers;
- the pod/Workload observer with a single clock domain;
- the metric provenance and censoring model;
- the comparison logic that checks inputs;
- the operator deploy/test workflow;
- reproducibility records.

**Reasons for original work:**
- The existing tools each cover one layer: cluster, simulation, scheduler, load or chaos.
- None of them records provenance or refuses invalid comparisons.
- The closest prior art, k8s-gpu-scheduler-lab and k8s-gpu-scheduler-benchmark, verifies only the
  default scheduler.

Full matrix: [build-vs-reuse.md](../research/build-vs-reuse.md) and
[dependency-matrix.md](../research/dependency-matrix.md).

## 4. Validation report

The commands, per-suite timings and raw outputs are in [validation-evidence.md](validation-evidence.md)
and [evidence/](evidence/). Final state of the integrated `main` branch:

| Suite | Command | Result |
|---|---|---|
| Static | `ruff check src tests`; `kuberep catalog validate` | clean; `ok: true` |
| Unit and contract | `pytest -q` | 300 passed |
| Integration | `pytest -m integration tests/integration` | 27 passed: backends 18, stacks 2, network 3, operator 3, trace 1 |
| Acceptance A–J | `pytest -m acceptance tests/acceptance` | round 2 on integrated main: 98 passed, 2 failed, 2 skipped. Both failures (B, G) and one skip (J) were fixed, and their files re-ran green |

**Acceptance scenarios executed** (spec §32):

| ID | Area | Result |
|---|---|---|
| A | fresh installation | passed |
| B | operator development | passed after two fixes (modify step generalised; diagnostics now include controller logs) |
| C | large virtual cluster | passed |
| D | scheduling stack comparison | passed |
| E | virtual GPU experiment | passed |
| F | real networking experiment | passed |
| G | workload replay | passed after its CPU-trace selection fix; one test skipped (`traces validate`) |
| H | failure handling (no fabricated success, nonzero exits) | passed |
| I | environment safety | passed |
| J | user experience / README walkthrough | 5/5 after README fixes |

**Experiment artifacts** committed under `examples/results/`:
- a default/Volcano/Kueue comparison (`compare-mixed-job-sizes`);
- a Chaos Mesh latency-injection run.

**Failed tests at release:** none known on the last runs of each suite.

**Skipped at release:** `test_g2_invalid_trace_rejected`. It needs a `kuberep traces validate`
command that does not exist.

**Unvalidated:**
- Linux and amd64 hosts;
- Docker Desktop, rootless Docker and Podman;
- the 3-node network memory footprint;
- the kustomize option of `deploy`;
- replaying remote datasets: only download and normalization were validated;
- KAI beyond the GPU comparison;
- integration CI on GitHub.

## 5. Independent review report

**Agents used.** Ten independent Claude Code subagent executions, plus the lead (main session):
- research (B, which spawned four sub-agents);
- implementation in isolated worktrees (C infrastructure, D scheduling, E traces, F networking,
  G operator workflow);
- QA (I);
- security, dependency and licensing review (J);
- senior review (K): twice, once on the architecture and once on the integrated code.

See [agent-assignments.md](agent-assignments.md).

**Methodology:**
- K reviewed the architecture after the vertical slice and before parallel work started.
- I wrote black-box acceptance tests from the spec alone, without reading the implementation, and
  ran them in two rounds.
- J and K reviewed the integrated tree read-only and wrote findings with severities.
- Policy: fix all critical, high and medium findings; fix lows when cheap, otherwise document them.

**Defects found and fixed:**
- K-ARCH: 21 findings (1 critical, 9 high), all fixed or mostly fixed.
- J-SEC: 17 findings (no critical or high); all medium and most low findings fixed.
- K-CODE: 17 findings (2 high, 6 medium), all fixed except one cosmetic remainder.
- QA round 1: 18 defects (QA-001…018).
- Acceptance round 2 exposed integration bugs between branches:
  - profiles naming unregistered collectors;
  - a mismatched state key;
  - run inputs dropping `workload_source`;
  - README command ordering;
  - diagnostics missing controller logs.

Per-finding dispositions: [review-findings.md](review-findings.md).

**Remaining findings:**

| ID | What remains |
|---|---|
| J-SEC-08 (partial) | charts are pinned by version and images by tag, not digest; digests are recorded per run |
| J-SEC-14 | a Helm values temp file is left behind (no secrets) |
| J-SEC-15 | dependencies have lower bounds only, no lock file |
| K-CODE-17 | three duplicate run-suffix helpers |
| QA-018 | `reset` empties the workload namespace; kept by design and documented |

**Limits of agent independence:**
- All agents are the same model family with the same training, so their blind spots are
  correlated.
- Role H (observability and metrics) was performed by the lead, who also designed the metric
  contracts. It was reviewed by I and K but never had an independent implementer.
- The lead integrated every branch, resolved the conflicts and fixed most review findings, so the
  fixes were not re-reviewed by a second agent; they were re-checked only by the test suites.
- QA's independence held for test design, not for test maintenance: after the review fixes, the
  lead adjusted three acceptance tests (B, G, J) whose assumptions were wrong. Each change is
  recorded in validation-evidence.md.

## 6. Autonomous engineering assessment

**How much was autonomous?** The whole lifecycle ran without human design input or code edits:
- research and the dependency survey;
- architecture and ADRs;
- planning;
- parallel implementation;
- integration;
- testing on real clusters;
- three reviews and their fixes;
- documentation;
- CI.

**Which tasks benefited from parallel agents?**
- Research: four parallel sub-surveys.
- The five implementation workstreams, which ran at the same time against a frozen core contract
  in separate worktrees with separate `KUBEREP_HOME`s and cluster-name suffixes.
- QA test writing, which ran alongside implementation.

Auto-discovered registries (decision 10) kept the merge conflicts few and small.

**Which defects did independent reviewers find?** The ones the lead had missed:
- The architecture review found that stalls were reported as success.
- It found that KWOK stage delays were unseeded.
- It found that kubectl-per-job submission distorted arrival timing.
- It found that the `existing` backend was unsafe.
- The code review found that `reset` deleted deployed operators' objects.
- It found that `run EXPERIMENT` ignored CLI overrides.
- It found that relist-observed bindings polluted latencies.
- QA found the integration-level breakage after the merge.

**Which architectural decisions were revised?** Decisions 12–20 in the
[decision log](decision-log.md):
- the outcome taxonomy, replacing boolean ok/failed;
- deterministic KWOK stages;
- API-client submission;
- Kueue admission measured by a client watch;
- verified in-place stack switching;
- a loopback wrapper for the KWOK API server;
- attach-only `existing` clusters;
- separating component ownership from experiment ownership.

**Which dependencies reduced effort?** KWOK (the fleet simulation), kind, the Helm charts of
Volcano, KAI and Chaos Mesh, Kueue's single manifest, and fortio's JSON output.

**Which dependencies introduced unexpected complexity?**
- KWOK: jitter semantics, nondeterministic default stage delays, and kwokctl mutating the user's
  kubeconfig while having no bind-address option.
- Volcano: readiness lag after install and fail-closed webhooks during uninstall.
- Kueue: suspended Jobs, only one-second timestamps, and v1beta2-only APIs.
- Kubernetes Python client 37: rejects legacy events.
- The corporate TLS proxy: it broke image pulls inside kind nodes (ADR 0006).

**Where did autonomy fail?**
- Integration was the weakest point. Branches built independently passed their own tests, but
  four bugs appeared only on the merged tree. All four were caught by the acceptance suite, not by
  the implementers.
- An engineering record (the security review's list of search terms) briefly contained private
  identifiers. The lead caught it before any push and rewrote the unpushed history.
- Agents sometimes reported success on tests that relied on stale assumptions. The lead had to
  re-run them on the integrated tree.

**Was human intervention required?** Three times, all for the environment, not the code:
- approving trust of the network's proxy CA inside the Colima VM;
- approving a permanent increase of `fs.inotify.max_user_instances` to 1024, which multi-node kind
  clusters need;
- granting standing approval to proceed without further confirmations.

The human also set the constraints on identity and privacy for the public repository.

**What remains unvalidated?** See section 4: other host platforms and container runtimes, CI
integration on GitHub, KAI beyond one comparison, replaying remote datasets, and the kustomize
deploy path.

## 7. Product limitations

- **Incomplete features:**
  - no `kuberep traces validate`;
  - no SimKube `.sktrace` reader;
  - no kube-burner churn runner (an extension example is documented);
  - no Containerlab topologies;
  - no Chainsaw integration;
  - no local image registry;
  - a redeploy does not prune objects removed from the manifests.
- **Simulation boundaries:**
  - KWOK pods do not run, so their durations are simulated and labelled as such;
  - virtual GPUs are capacity numbers only;
  - laptop networking is not data-centre networking.
- **Environmental blockers:**
  - multi-node kind needs a raised inotify limit on Linux VMs;
  - behind TLS-intercepting proxies, `KUBEREP_EXTRA_CA_FILE` must be set;
  - Kubernetes 1.37 is outside Volcano 1.16's published support matrix.
- **Unsupported or untested platforms:** Linux, amd64, Windows, Docker Desktop and Podman.
  Cluster runs used only macOS arm64 with Colima.
- **Technical debt:**
  - images pinned by tag, not digest;
  - no dependency lock file;
  - a leftover Helm temp file;
  - duplicate run-suffix helpers;
  - the KAI integration is experimental.

## 8. Quick start (verified)

This is the README walkthrough, which acceptance J runs end to end:

```bash
git clone https://github.com/odedyohanan/kuberep && cd kuberep
uv venv && uv pip install -e '.[dev]'
source .venv/bin/activate
kuberep doctor
```

```bash
kuberep up gpu-scheduling
kuberep run --scenario gpu-fragmentation --seed 42 --smoke
kuberep down -y
```

Results are written to `./results/<run-id>/`; start with `report.md`. Other workflows (operator
development, stack comparison, network experiments, trace replay) are in the README's "Common
tasks" section.
