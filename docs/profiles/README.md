# Profiles and support levels

A profile's `status` (shown by `kuberep catalog list`) says how much KubeREP promises about it.

| status | meaning | rule |
|---|---|---|
| `validated` | **supported** | A green integration test **and** a real use: a benchmark task or a project that depends on it. The agent guides steer agents here. Breakage is a bug fixed first. |
| `partially-validated` | tested, not yet used | Integration or acceptance tests have passed, but nothing real depends on it yet. It works as documented, with no promise beyond that. |
| `experimental` | works as tested earlier, no promise | It was validated once (see its page). It is not exercised regularly, and the guides do not point agents to it. It can change or be removed. |

A profile moves up when it meets the rule and moves down when it stops meeting it (its test goes red,
or its only use goes away). An `experimental` profile that stays unused is a candidate for removal.
Removal is announced in the plan and the changelog, and git keeps the code.

## Current levels (2026-12-21)

| profile | status | why |
|---|---|---|
| [operator-dev](operator-dev.md) | validated | `test_operator_dev` integration test; the inner-loop benchmark (40+ agent sessions on the operator and Kueue tasks) |
| [scheduler-large-scale](scheduler-large-scale.md) | validated | backend, recorder and control-plane-args integration tests; agent proof runs 1-3; the PKS recipe extends it |
| [batch-scheduling](batch-scheduling.md) | partially-validated | `test_stacks` (default, Volcano, Kueue); no real use yet. For a single Kueue cluster, the benchmark used `operator-dev` plus `kuberep component install kueue` |
| [gpu-scheduling](gpu-scheduling.md) | experimental | validated once (see its page); no real use |
| [network-research](network-research.md) | experimental | its integration suite passed 5 of 6 runs; no real use |
| [resilience-testing](resilience-testing.md) | experimental | validated once; no real use |

`controller-dev` was merged into `operator-dev` on 2026-12-21. It was the same cluster, scenarios and
workflow under a second name. `kuberep up controller-dev` now says so and names the replacement.
