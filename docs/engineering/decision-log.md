# Decision log

Significant decisions; ADRs in `docs/adr/` hold the rationale for the major ones.

| # | decision | why | alternatives considered |
|---|---|---|---|
| 1 | Python 3.11 + pydantic v2 + Typer + official kubernetes client; kubectl/helm subprocesses with explicit `--kubeconfig` (ADR 0001) | typed config + JSON schema; reuse kubectl's apply semantics instead of reimplementing | custom API client (rejected, spec §8.3) |
| 2 | Hybrid kind + in-cluster KWOK backend (ADR 0002) | Volcano/Kueue controllers need real nodes; experiments need virtual fleets | kwokctl-only (cannot run controllers), real nodes only (cannot scale/GPU) |
| 3 | Vendor KWOK v0.8.0 manifests + "general" pod stages | per-pod completion delay annotation; offline-reproducible pin | fetch at runtime (network-dependent) |
| 4 | Set KWOK `jitter-delay` = `delay` | research found jitter < delay collapses delays to ~5 s; equal values make durations deterministic | default jitter (non-deterministic) |
| 5 | kwokctl with `--kubeconfig ""` + `KWOK_WORKDIR` + checksum guard (ADR 0005) | kwokctl merges into the user's kubeconfig by default | `KUBECONFIG` redirection (first draft; superseded by research) |
| 6 | Client-side pod watch timing; provenance on every metric (ADR 0004) | API timestamps have 1 s resolution; must not present simulated numbers as measured | API timestamps only |
| 7 | GPU allocation/fragmentation from 1 s snapshots of active pods | first draft counted every pod ever bound, overstating allocation after completions (caught by lead self-review) | end-of-run snapshot |
| 8 | Raw JSON event listing | kubernetes-client 37 typed model rejects legacy events without `eventTime` (found in vertical slice) | typed list (crashed run) |
| 9 | Home-directory redaction in all artifacts | artifacts may be committed/shared; must not leak local paths | none |
| 10 | Auto-discovered registries (`scenarios/*`, `scheduling/stack_*`, `cli_*`) | parallel agents add modules without editing shared lines | central registration lists (merge conflicts) |
| 11 | No numpy | stdlib `random` is sufficient for seeded generation; keeps Python 3.11 floor | numpy (needs 3.12 for current release) |
| 12 | Outcome taxonomy succeeded / incomplete / failed / timeout / interrupted; stall is never success unless the scenario declares it | architecture review K-ARCH-03: first draft reported stalls as success | boolean ok/failed |
| 13 | Pin KWOK create/ready/init/delete stage delays to 0 (only completion delay is simulated) | K-ARCH-04: unseeded 1-5 s delays made simulated occupancy nondeterministic | default stage delays |
| 14 | API-client worker pool for submission instead of one kubectl per job | K-ARCH-05: kubectl startup dominated arrival timing at scale | kubectl apply per job |
| 15 | Kueue admission measured by a client watch on Workloads; server timestamps only as cross-check | Kueue suspends Jobs (no pods) until admission; server time has 1 s resolution | server `lastTransitionTime` only |
| 16 | In-place stack switch must prove the old stack is gone, else fall back to recreate | K-ARCH-13: leftover fail-closed webhooks would contaminate the next stack's results | trust uninstall |
| 17 | KWOK API server behind a docker wrapper that publishes on 127.0.0.1 | kwokctl has no bind-address option; spec requires loopback-only API servers | accept 0.0.0.0 (rejected: exposes cluster-admin API) |
| 18 | `existing` clusters are attach-only by default; component install/deploy need explicit opt-in and never touch unowned objects | K-ARCH-01 / J-SEC-02 | full access with a warning |
| 19 | Profile collectors list only registered collectors; runner-internal data (fortio, controller logs) is always collected by the runner | integration bug: four profiles named unregistered collectors after merging | register no-op collectors (misleading) |
| 20 | Deployed operator objects carry `kuberep.dev/component`; experiment cleanup selects owned *and not* component objects | K-CODE-01: reset deleted an operator's PriorityClasses and Jobs | separate ownership label values |

## Disagreements and their resolution

- **Stall semantics (Agent D vs core):** D asked for a longer stall window because gang/quota stacks
  hold pods back for a long time. Resolution: progress means "bound or running pods whose simulated
  duration has not elapsed", not "state changed", so long admission waits are not stalls. D's
  `stall_s=120` workaround is no longer needed.
- **QA-018 (`reset` empties the workload namespace):** QA classed it as a defect. Agent C kept the
  behaviour (the namespace is KubeREP's own and is documented as such) and documented it; the lead agreed.
- **Kueue + real target (K-CODE-06):** fixing the flavors to cover real nodes would turn host capacity
  into a quota. Resolution: refuse the combination instead of producing a misleading comparison.
- **Scenario restriction by profile (K-CODE-14):** enforcing it could block exploratory use.
  Resolution: enforce it (profiles are the validated scope); users can write their own profile.
