# KubeREP — Kubernetes Reproducible Experimentation Platform

KubeREP creates disposable, local Kubernetes environments for a specific purpose and runs
**reproducible experiments** in them: operator development, scheduler experiments on thousands of
virtual nodes, batch and GPU scheduling comparisons (default scheduler, Volcano, Kueue), network
and resilience tests.

It is a composition layer over proven tools — [kind](https://kind.sigs.k8s.io/),
[KWOK](https://kwok.sigs.k8s.io/), kubectl, Helm and upstream controllers. It does not reimplement
them. On top of them it adds:

- a validated catalog of profiles, topologies, components, scenarios and traces;
- capability checks that refuse an experiment the chosen environment cannot honestly run;
- a canonical batch workload model and adapters that render it for each scheduling stack;
- observation with **metric provenance**: every number says whether it was *measured*, *derived*,
  *simulated*, *estimated* or is *unavailable*;
- reproducible result artifacts, comparisons that check their inputs match, and safe cleanup.

> Status: `v0.1`, every profile is **experimental**. Validated on macOS arm64 with Colima.
> See [Limitations](#limitations).

## Quick start

Prerequisites: Python ≥ 3.11, Docker (Docker Desktop, Colima or Linux Docker), `kind`, `kwokctl`,
`kubectl` and `helm`. `kuberep doctor` checks all of them and prints install hints.

```bash
git clone https://github.com/odedyohanan/kuberep && cd kuberep
uv venv && uv pip install -e '.[dev]'   # or: python -m venv .venv && .venv/bin/pip install -e '.[dev]'
source .venv/bin/activate
kuberep doctor
```

Run a GPU scheduling experiment on virtual GPU nodes (no GPU needed), then tear it down:

```bash
kuberep up gpu-scheduling                       # kind control plane + KWOK virtual GPU nodes
kuberep run --scenario gpu-fragmentation --seed 42 --smoke
kuberep down -y
```

Every run writes a directory under `./results/<run-id>/` with `report.md`, `metrics.json`,
`effective-config.yaml`, the exact workload, the rendered Kubernetes objects, pod timelines,
events, environment and dependency versions, and the commands executed.

## Profiles

| Profile | Status | Backend | For |
|---|---|---|---|
| `operator-dev` | **validated** | kind (1 node) | build, deploy and test an operator or controller: `kuberep deploy ./my-operator` |
| `scheduler-large-scale` | **validated** | KWOK | scheduler/control-plane experiments on large virtual fleets |
| `batch-scheduling` | partially-validated | hybrid | batch admission and placement; stacks `default`, `volcano`, `kueue` |
| `gpu-scheduling` | experimental | hybrid | heterogeneous virtual GPU fleets, GPU fragmentation |
| `network-research` | experimental | kind | real container networking, client/server and microservice graphs |
| `resilience-testing` | experimental | kind | pod kill / scale-to-zero under live traffic, recovery time |

*Validated* profiles are supported: each has a green integration test and a real use. The others
work as tested earlier, without that promise. The rule is in [docs/profiles/README.md](docs/profiles/README.md).

`kuberep catalog list` shows profiles, topologies, components, scenarios and traces;
`kuberep catalog show gpu-scheduling` shows one in full. Profile guides are in
[docs/profiles/](docs/profiles/).

*Hybrid* means a real kind control plane (and optionally real workers) plus KWOK-simulated
nodes. Scheduling decisions are made by the real scheduler; virtual pods never run containers.
KWOK fakes their lifecycle, so their runtime is **simulated** and reported that way.

## Common tasks

```bash
# Environments (persistent until `down`; isolated kubeconfig, never touches ~/.kube/config)
kuberep up scheduler-large-scale -t fleet.count=200    # override a topology pool
kuberep status
kuberep verify                                         # PASS/FAIL per check with a fix; exit 1 on failure
kubectl --kubeconfig "$(kuberep kubeconfig)" get nodes
kuberep run --scenario batch-burst --seed 7 -p jobs=200
kuberep run --scenario trace-replay --trace google-2011-sample --seed 11
kuberep stop
kuberep start
kuberep reset                                          # clear experiment state, keep the cluster
kuberep down -y

# Experiment files describe environment + workload; this one creates and removes its own env
kuberep validate examples/experiments/gpu-fragmentation.yaml
kuberep run examples/experiments/gpu-fragmentation.yaml

# Compare scheduling stacks on the same seeded workload (temporary batch-scheduling env)
kuberep compare --profile batch-scheduling --stacks default,volcano,kueue --scenario mixed-job-sizes --seed 1

# Operators
kuberep up operator-dev
kuberep deploy ./examples/operator
kuberep run --scenario controller-reconciliation
kuberep test
kuberep down -y

# Traces (bundled samples work offline; remote datasets need `kuberep traces fetch NAME`)
kuberep traces list
```

Add `--json` for machine-readable output and `-v` to log every external command.

## Project recipes and AI agents

A project can keep its own environments in a `.kuberep/` folder at its root. A recipe extends a
shipped profile and adds what the project needs:

```yaml
# .kuberep/profiles/my-env.yaml
apiVersion: kuberep.dev/v1alpha1
kind: Profile
metadata: {name: my-env}
spec:
  extends: scheduler-large-scale
  topology: {parameters: {fleet.count: 20}}
  add_components: [observability]   # Prometheus + Grafana next to the cluster
  add_collectors: [recorder]        # Parquet dataset per run (pip install 'kuberep[datasets]')
```

`kuberep up my-env` then works from anywhere in the project. See [docs/extending.md](docs/extending.md).

KubeREP is meant to be driven by coding agents. `kuberep agent-guide` prints a usage contract of
at most 60 lines. The same text ships as a Claude Code skill
([integrations/claude-code/skills/kuberep/](integrations/claude-code/skills/kuberep/SKILL.md)) and as
an [AGENTS.md block](integrations/AGENTS.md) for other agents.

## Python SDK

```python
from kuberep import Lab

with Lab(profile="gpu-scheduling", name="gpu-demo") as lab:   # destroyed on exit if created here
    result = lab.run("gpu-fragmentation", seed=42, smoke=True)
    print(result.summary())
    result.assert_success()
    print(result.value("gpu_fragmentation_mean_while_pending"))

    comparison = lab.compare(["default", "volcano"], "mixed-job-sizes", seed=1)
    print(comparison.summary())
```

`lab.kube` gives the official Kubernetes Python clients for anything KubeREP does not wrap. A pytest
plugin provides a `kuberep_lab` fixture. See [examples/python/](examples/python/).

## Reproducibility, stated precisely

KubeREP reproduces **inputs**, not timings. With the same seed, catalog and versions:

- the workload is identical (same `workload_checksum`), and so are the rendered objects and the
  simulated job durations (KWOK stage delays are pinned);
- the run records an `inputs_fingerprint`, the resolved configuration, image digests, KWOK stage
  checksums, catalog entry checksums and the KubeREP git revision;
- scheduling latencies, API server timing and anything measured on real containers vary between
  runs. Each result lists its known sources of nondeterminism.

`kuberep compare` refuses to present runs as comparable when their inputs differ.

## Safety

- Each environment has its own kubeconfig under `~/.kuberep/envs/<name>/`. KubeREP never reads or
  writes your default kubeconfig.
- API servers are bound to loopback. Cluster names are prefixed `kuberep-`.
- KubeREP only deletes objects it labels `kuberep.dev/owned-by=kuberep`. Using an existing cluster
  needs an explicit `--kubeconfig … --allow-existing`.
- A failed `up` collects diagnostics and destroys what it created. Ctrl-C stops a run, cleans up its
  objects and exits 130.

## Limitations

- Virtual (KWOK) nodes do not run containers: no real CPU/memory contention, networking or GPU
  behavior. Pod runtimes on them are simulated.
- kind nodes report the host's capacity, so CPU/memory sizes of real pools are not enforced.
- Results reflect a single laptop-class machine. They are not production performance predictions.
- Validated on macOS arm64 (Colima). Linux and amd64 are expected to work but are not yet validated.
- Many kind clusters at once can exhaust the Docker VM's inotify instances; raise
  `fs.inotify.max_user_instances` (kind recommends 512+). See
  [docs/troubleshooting.md](docs/troubleshooting.md).

## Documentation

- [Architecture](docs/architecture/overview.md) and [metrics and provenance](docs/architecture/metrics.md)
- [Extending KubeREP](docs/extending.md): catalog entries, scheduling stacks, scenarios, collectors
- [Traces](docs/traces.md) · [Workload files](docs/workloads.md) · [Datasets](docs/datasets.md) · [Troubleshooting](docs/troubleshooting.md)
- [Architecture decision records](docs/adr/) · [Engineering records](docs/engineering/)

## License

MIT, see [LICENSE](LICENSE). Vendored and bundled third-party files are listed in
[THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).
