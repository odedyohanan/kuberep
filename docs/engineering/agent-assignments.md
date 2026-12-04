# Agent assignments

Agents were real, independent Claude Code subagent executions (not role labels on one context).
Implementation agents worked in isolated git worktrees on their own branches; the technical lead
integrated the branches. Each agent had its own `KUBEREP_HOME` and environment-name suffix so
clusters never collided on the shared Docker VM.

| role (spec §5.1) | executed as | scope | isolation |
|---|---|---|---|
| A Principal Architect / Tech Lead | main session | architecture, contracts, vertical slice, integration, final report | main checkout |
| B OSS Research | subagent (+4 sub-subagents it spawned) | `docs/research/*` | main checkout, docs/research only |
| C Infrastructure & lifecycle | subagent | backends, safety, lifecycle, resource footprints, scheduler-large-scale | worktree |
| D Scheduling systems | subagent | Volcano + Kueue stacks, stack switching, batch/gpu profiles, compare | worktree |
| E Workload & trace | subagent | trace catalog, ingestion, normalization, replay, `kuberep traces` | worktree |
| F Networking & distributed systems | subagent | network-research, resilience-testing, traffic generation, fault injection | worktree |
| G SDK / DX (operator workflow) | subagent | `kuberep deploy/test`, example operator, reconciliation scenarios | worktree |
| H Observability & data | main session (A) | metric provenance model, pod observer, artifacts, comparison | main checkout |
| I QA & independent verification | subagent | black-box acceptance tests from the spec only | worktree |
| J Security, dependency & licensing | subagent (after integration) | review | read-only + report |
| K Independent senior reviewer | subagent (after integration) | review | read-only + report |

Roles combined: H was performed by the lead because the metric/provenance model is a core contract
the other agents build on. This is recorded as a limitation of independence for that area; QA (I)
and the senior reviewer (K) review it independently.
