# Implementation status

Status words: **validated** means it ran end to end on a real cluster on the validation host, with
recorded evidence. **Partially validated** means the main paths are validated and named sub-features
are not. **Experimental** means it is implemented, but the scope is narrower or the evidence lighter.
Every profile is labelled `experimental` or `partially-validated` in the catalog, because only one
host platform was tested.

## Profiles

| Profile | Backend | Implementation | Validation | Components | Scenarios | Tested platform | Main limitations |
|---|---|---|---|---|---|---|---|
| operator-dev | kind (1 node) | complete | validated: integration 3/3, acceptance B | none (your operator via `kuberep deploy`) | controller-reconciliation, controller-restart-recovery | darwin-arm64, Colima, kind v0.33.0 | single node; no registry (images go in with `kind load`); a redeploy does not remove objects dropped from the manifests |
| controller-dev | kind (1 node) | complete (same infrastructure as operator-dev) | validated by a recorded session | none | same as operator-dev | same | same as operator-dev |
| scheduler-large-scale | kwok | complete | validated: 50/200 nodes, acceptance C | none | scale-arrivals, homogeneous-batch, batch-burst, resource-exhaustion, priority-competition, trace-replay | darwin-arm64 | no real containers; pod runtimes are simulated |
| batch-scheduling | hybrid | complete | partially validated: compare default/Volcano/Kueue, in-place switching | stacks: Volcano 1.16, Kueue 0.21 | batch-burst, homogeneous-batch, mixed-job-sizes, priority-competition, resource-exhaustion, trace-replay | darwin-arm64, k8s 1.37 | Kubernetes 1.37 is outside Volcano 1.16's published support range; Kueue quota is per pool, not per node |
| gpu-scheduling | hybrid | complete | partially validated: 4-stack GPU comparison | stacks: Volcano, Kueue, KAI (optional) | mixed-gpu-jobs, gpu-fragmentation, batch-burst, trace-replay | darwin-arm64, k8s 1.37 | virtual GPUs only: no device plugin, MIG or GPU sharing; KAI consolidation can evict running pods |
| network-research | kind (3 nodes) | complete | validated: integration 3/3 incl. cross-node, acceptance F | Chaos Mesh 2.8.9 (optional) | client-server, microservice-chain, microservice-fanout, cross-node, latency-injection | darwin-arm64 | laptop network stack, not data-centre networking; 3-node memory not measured |
| resilience-testing | kind | complete | validated: pod-kill and scale-to-zero recovery | none | pod-kill-recovery, service-outage-recovery | darwin-arm64 | deterministic single faults only; no node failure, partitions or chaos schedules |

## Cross-cutting features

| Feature | Status |
|---|---|
| CLI (`kuberep`) and Python SDK (`Lab`) with the same operations | validated |
| Catalog: built-in and user directories, validation, JSON schemas | validated |
| Capability checks before provisioning or running | validated (unit and acceptance) |
| Environment safety: isolated kubeconfig, loopback API, ownership, foreign-cluster refusal | validated (integration, acceptance I, security review) |
| Metric provenance, censoring, comparisons that check their inputs | validated (unit honesty tests, integration) |
| Reproducibility record: effective config, fingerprint, digests, checksums | validated (identical checksums across seeded runs) |
| Trace catalog: 3 bundled samples, 4 remote datasets with fetch and checksum | validated: bundled replay, remote fetch and normalization |
| Plugins: stacks, runners and collectors via entry points or `KUBEREP_PLUGINS` | validated by unit and docs examples |
| pytest plugin (`kuberep_lab` fixture) | partially validated: fixture logic tested; creating a cluster through the fixture is not |
| CI workflow | written, and validated locally (static and unit); integration runs only on manual dispatch and has not been run on GitHub |

## Not implemented

| Item | Why |
|---|---|
| SimKube `.sktrace` reader | deferred (format coupling; see docs/traces.md) |
| kube-burner churn runner | kube-burner not available on the validation host; the `churn` example in docs/extending.md shows how to add one |
| Containerlab network topologies | Linux-only, mostly amd64 images; no current profile needs it |
| Chainsaw integration for operator tests | not installed; KubeREP's reconciliation runner measures timing, which Chainsaw does not |
| `kuberep traces validate FILE` | invalid traces are rejected when normalized or run instead |
| Local image registry | `kind load` is enough for one cluster |
