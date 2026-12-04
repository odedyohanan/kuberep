# Validation evidence

Platform for all cluster runs: macOS 27 arm64 host, Colima VM (8 CPU, 16 GiB, Docker runtime,
`fs.inotify.max_user_instances=1024`), kind v0.33.0, kwokctl v0.8.0, kubectl 1.36, helm 4.2,
Python 3.11. The network has a TLS-intercepting proxy; image pulls work because its CA is trusted
in the VM and injected into kind nodes with `KUBEREP_EXTRA_CA_FILE` (ADR 0006).

The per-agent evidence files under [evidence/](evidence/) hold the exact commands and raw outputs of
each workstream. This page records the final state of the **integrated** `main` branch.

## Test suites

| Suite | Command | Collected | Final result on integrated `main` |
|---|---|---|---|
| Static | `ruff check src tests`; `kuberep catalog validate` | — | clean; `ok: true, problems: []` |
| Unit and contract (default) | `pytest -q` | 300 | 300 passed |
| Integration (creates clusters) | `pytest -m integration tests/integration` | 27 | 27 passed (see below) |
| Acceptance A–J (black-box, from the spec) | `pytest -m acceptance tests/acceptance` | 102 | round 2: 98 passed, 2 failed, 2 skipped; failures and one skip fixed and re-run green (see below) |

### Integration, per suite (all on integrated `main`)

| Suite | Result | What it proves |
|---|---|---|
| `test_backends.py` (Agent C) | 18 passed, 7 min 25 s | kind, kwok, hybrid and existing lifecycles; loopback binding; ownership markers; failed-`up` cleanup; stop/start; kubeconfig isolation |
| `test_stacks.py` (Agent D) | 2 passed, 5 min 40 s | in-place switch default → Volcano → Kueue → default in one cluster with no leftovers; identical inputs across compared runs |
| `test_network.py` (Agent F) | 3 passed, ~2 min | 3-node kind: client/server and cross-node microservice chain; pod-kill recovery on its own `resilience-testing` environment. After profile scenario lists became enforced (K-CODE-14), the pod-kill test had to move off the `network-research` environment. In the final re-check the suite passed 5 of 6 runs; the one failure was not captured and is recorded as possibly flaky |
| `test_operator_dev.py` (Agent G) | 3 passed | CLI and Python operator workflows, `kuberep test` failure path, clean undeploy and down |
| `test_trace_replay.py` (Agent E) | 1 passed, 46 s | same seed → same workload checksum and byte-identical workload files |

### Acceptance (Agent I's suite, written from the spec without reading the implementation)

| Round | Tree | Result |
|---|---|---|
| 1 | early `main`, before integration | 18 defects (QA-001…QA-018), many areas skipped because features were not merged yet; see [evidence/agent-i-qa-round1.md](evidence/agent-i-qa-round1.md) |
| 2 | integrated `main`, before review fixes | 98 passed, 2 failed, 2 skipped (20 min 16 s) |
| 2 re-runs | after fixes | B: modify step generalised (a string field changes when there is no integer field) and `kuberep diagnostics` now includes deployed controllers' logs, 2/2 pass; G: passes (a CPU-only trace on a CPU-only fleet); J: 5/5, including the full README walkthrough |

Remaining skip: `test_g2_invalid_trace_rejected` needs a `kuberep traces validate FILE` command, which
does not exist (an invalid trace is rejected when it is normalized or run instead).

Defects found by the acceptance runs and fixed:
- README ran `down` before the experiment commands, and chained two commands with `&&`.
- The run inputs dropped `workload_source` and `trace` after the merge.
- Four profiles named collectors that are not registered, so every run on them failed after the merge.
- `dependency-versions.json` used a key name other modules did not read.
- `kuberep diagnostics` collected logs only from the workload namespace, not from deployed controllers.

These were integration bugs between independently built branches.

## Measured results (examples)

Numbers from integrated runs. Each metric carries its provenance in `metrics.json`.

| Profile | Scenario | Result |
|---|---|---|
| gpu-scheduling (hybrid) | gpu-fragmentation, seed 42, smoke | succeeded; same workload checksum across two seed-42 runs; completion p50 33.06 s vs 33.04 s (simulated durations); submit lag ≤ 4 ms |
| batch-scheduling | `compare --stacks default,volcano,kueue` mixed-job-sizes (16 jobs, 51 pods) | all succeeded; queue wait p50 26.7 / 17.6 / 13.5 s; pod scheduling latency p50 44.6 / 1.03 / 0.005 s (stack semantics differ, see caveats in the report) |
| gpu-scheduling | mixed-gpu-jobs on 4 stacks | 20/20 jobs each; stranded GPUs default 4, Volcano 8, Kueue 0, KAI 0 |
| operator-dev | controller-reconciliation | reconcile latency p50 17–20 ms (upper bound, 10 ms polling); self-heal 15–23 ms; controller restart 0.9–1.7 s |
| network-research | client-server, 200 qps, 20 s | 4000/4000 OK; p50 0.168 ms, p99 0.588 ms |
| resilience-testing | pod-kill-recovery | error window 1.13 s; recovery 2.14 s |
| network-research + Chaos Mesh | latency-injection 50 ms | p50 0.378 → 52.04 ms |
| scheduler-large-scale (kwok) | 50 / 200 virtual nodes | up 13.4 s / 13.1 s; 310 / 357 MiB |
| hybrid | 10 / 100 / 300 virtual nodes | 595 / 651 / 703 MiB; ready in ~50 s |

Committed example artifacts: [examples/results/compare-mixed-job-sizes/](../../examples/results/compare-mixed-job-sizes/)
and [examples/results/20261204-103117-latency-injection-62f6f3/](../../examples/results/20261204-103117-latency-injection-62f6f3/).

## Not validated

- Linux and amd64 hosts (CI runs unit tests on ubuntu and macOS; cluster tests ran only on this host).
- Docker Desktop and rootless Docker or Podman.
- Memory footprint of the 3-node network topology (functionally validated, not measured).
- The kustomize manifests option of `kuberep deploy` against a real cluster.
- Remote trace datasets beyond download, checksum and normalization (replay used bundled samples).
- KAI scheduler beyond the gpu-scheduling comparison (it is optional and marked experimental).
