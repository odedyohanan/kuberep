# KubeREP architecture

KubeREP is a composition and experimentation layer. It **does not** provision clusters, schedule
pods or simulate nodes itself; it drives kind, KWOK, kubectl, Helm and upstream controllers, and
adds what they lack: a validated catalog, capability checks, a canonical workload model,
stack adapters, observation with provenance, reproducible artifacts and safe cleanup.

```
             CLI (typer)                  Python SDK (Lab)
                  \                          /
                   +------ Lab (lab.py) ----+        state.py: ~/.kuberep/envs/<env>/{state.json,kubeconfig}
                   |  lifecycle, stack switching, run, compare, reset
     +-------------+-------------+-------------------+-------------------+
     |             |             |                   |                   |
 Catalog       Backends      Components        Scheduling stacks     Scenarios ---> Observe ---> Results
 (YAML +       kind/kwok/    helm|manifest     default/volcano/      batch,         pod watch,    artifact dir,
 pydantic)     hybrid/       install, ready,   kueue/(plugins)       network,       events,       metrics w/
               existing      functional check  render(Job)->objs     reconciliation metrics       provenance,
                                                                      ...                          comparison
```

## Package boundaries (`src/kuberep/`)

| module | responsibility | must not |
|---|---|---|
| `config.py` | typed, versioned models (`kuberep.dev/v1alpha1`): Profile, Topology, Component, Scenario, Experiment | talk to clusters |
| `catalog/` | load built-in + user catalog dirs (`KUBEREP_CATALOG_PATH`), resolve overrides, cross-validate | provision |
| `backends/` | cluster lifecycle only (create/start/stop/ready/topology/diagnostics/destroy), capability declaration | install stacks or workloads |
| `components/` | install upstream components (pinned Helm chart / manifest), readiness, functional check, uninstall | decide which stack is active |
| `scheduling/` | stack = layered composition (admission, queue manager, pod scheduler, job controller); adapter renders canonical `Job` to native objects and reports unsupported semantics | hide semantic differences |
| `workloads/` | canonical `BatchWorkload`, seeded synthetic generator; `traces/` adapters produce the same model | touch the cluster |
| `scenarios/` | runners per scenario `type`; submit, observe, compute metrics, cleanup run-labelled objects | outlive their run |
| `observe/` | pod watch observer, events, metric computation, `Metric` with provenance | invent values |
| `results.py`, `compare.py` | artifact directory, reports, comparisons with input-equality check | — |
| `safety.py` | isolated kubeconfig, loopback API check, ownership labels | — |

## Backends and capabilities

| backend | nodes | capabilities |
|---|---|---|
| `kind` | real (containers) | real-containers, real-network, control-plane, image-loading, stop-start |
| `kwok` | virtual only (kwokctl, docker runtime) | virtual-nodes, pod-lifecycle-simulation, control-plane, stop-start |
| `hybrid` | kind control-plane + in-cluster KWOK controller | union of both (+ virtual-gpus if the topology has GPUs) |
| `existing` | whatever the user registered (opt-in `--allow-existing`) | real-containers, real-network, control-plane |

Scenarios and components declare `requires_capabilities`; mismatches are rejected **before**
provisioning (`kuberep validate`, `Lab.__init__`, `Lab.run`). Example: a network scenario on
`kwok` fails with a `CapabilityError` — it can never be silently "executed" on fake nodes.

Why `hybrid`: Volcano/Kueue controllers and webhooks are real pods that need a real node, while
experiments target virtual fleets. Standalone kwokctl clusters cannot run those controllers.

## Virtual nodes and simulated execution

Virtual nodes are KWOK `Node` objects (annotation `kwok.x-k8s.io/node: fake`, taint
`kwok.x-k8s.io/node=fake:NoSchedule`, labels `kuberep.dev/pool`, `kuberep.dev/node-kind=virtual`).
Capacity (cpu, memory, `nvidia.com/gpu`) is **advertised only**. Pod lifecycle is driven by the
upstream KWOK "general" pod stages (vendored, v0.8.0): Job-owned pods complete after the
`pod-complete.stage.kwok.x-k8s.io/delay` annotation, which the adapters set from the job's declared
duration (jitter set equal to delay for determinism). Scheduling decisions are **real**
(kube-scheduler / volcano-scheduler bind pods through the real API); execution is **simulated**.

## Scheduling stacks are compositions, not interchangeable schedulers

```
default : -              | -                  | kube-scheduler   | batch/v1 Job controller
volcano : -              | Volcano Queue      | volcano-scheduler| Volcano Job controller (gang via minAvailable)
kueue   : Kueue admission| ClusterQueue/Local | kube-scheduler   | batch/v1 Job controller (suspend until admitted)
```

Adapters render the same canonical job into native objects and append `semantic_notes` for
anything they cannot honour (e.g. `min_available` on the default stack). Comparisons print each
stack's documented semantics next to the numbers.

Switching: `in-place` (reset workload namespace and stack objects, remove components unused by the
new stack, install + functionally verify the new one) or `recreate` (destroy + rebuild from the same
profile). The strategy is recorded in every result's `inputs.switch_strategy`.

## Experiment lifecycle and data flow

1. Resolve profile (+ overrides) and topology; validate capabilities, components, stack (no infra yet).
2. `up`: backend create → loopback/isolation check → topology → nodes Ready → components (ordered by
   `depends_on`, conflicts rejected) → default stack. Failure → diagnostics + destroy (no orphaned clusters).
3. `run`: build deterministic workload (seed → checksum) → stack setup → submit at arrival offsets →
   pod watch + 1 s snapshots → completion / stall / timeout → metrics → artifacts → delete
   run-labelled objects (also on failure/interrupt).
4. `reset` / `down`.

## Metric provenance

Every metric carries `provenance ∈ {measured, derived, simulated, estimated, unavailable}` and a
`source`. Scheduling latency is measured client-side from a pod watch (object timestamps have 1 s
resolution); completions on KWOK are `simulated`; GPU allocation/fragmentation are `derived` from
requests vs advertised capacity and explicitly **not utilization**. See `metrics.md`.

## Safety

* Each environment has its own kubeconfig under `KUBEREP_HOME`; the default kubeconfig is never read
  or written (kwokctl is run with `--kubeconfig ""`, and its effect on default kubeconfig files is
  checksummed before/after every call).
* Managed environments must point at a loopback API server; anything else raises `SafetyError`.
* Clusters are named `kuberep-<env>`; objects carry `kuberep.dev/owned-by=kuberep`; runs carry
  `kuberep.dev/run=<id>`. Cleanup deletes only labelled objects / KubeREP namespaces.
* The `existing` backend is opt-in, never destroyed, and its topology is never modified.

## Extension points

Profiles, topologies, scenarios and components: YAML in a directory on `KUBEREP_CATALOG_PATH`.
Scheduling stacks: subclass `SchedulingStack`, register via entry point `kuberep.stacks` or
`KUBEREP_PLUGINS`. Scenario runners: `register_runner`. Functional checks: `@functional_check`.
See `docs/extending.md`.
