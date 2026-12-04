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
