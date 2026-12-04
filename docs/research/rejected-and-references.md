# Rejected Alternatives, Architectural References, Implementation References

KubeREP — Kubernetes Reproducible Experimentation Platform. Observed 2026-12-04. All GitHub repos below were reached via `gh api`; none returned 404. The CODEF and EnOSlib GitLab projects were reached via the GitLab API.

## Rejected / not selected

| Candidate | Reason |
|---|---|
| ClusterLoader2 (as integration) | No versioned releases or binaries (Go build from source); duplicates kube-burner. Kept as reference for measurement/SLO definitions. |
| k6 | AGPL-3.0; fortio covers HTTP/gRPC load with simpler JSON. |
| Locust | Python master/worker overhead; not needed for request-load experiments. |
| Tilt, Skaffold (as dependencies) | App inner-loop tools; not needed for experiment environments. Users may use them independently. |
| SimKube (as default runtime) | amd64-only images, no skctl binaries (Rust build), mandatory cert-manager, Prometheus operator, kustomize-only install. **Deferred**, not permanently rejected; trace format reused via independent reader. Never contribute upstream (AI policy). |
| EnOSlib / Kiso (as dependencies) | GPL-3.0 (EnOSlib), Kiso depends on it; aimed at remote testbeds. |
| iDynamics (code reuse) | No LICENSE file → no reuse rights. Ideas only. |
| podsmith (as dependency) | Alpha, single maintainer, 0 stars, Python `<3.14` cap. |
| kube-scheduler-simulator (as required component) | Web UI; stale since 2025-09. Optional future integration. |
| Containerlab (default) | Linux-only, needs VM on macOS; most NOS images amd64-only; irrelevant to scheduler profiles. Deferred. |
| Testcontainers K3s as main backend | K3s ≠ kind (spec requires kind backend); fine for unit/integration tests only. |

## Architectural references

| Project | What to learn | License |
|---|---|---|
| testcontainers-python | context-manager lifecycle, wait strategies (log line "Node controller sync successful"), `config_yaml()` kubeconfig extraction | Apache-2.0 |
| kubernetes-sigs/e2e-framework | Environment → Feature → Step lifecycle, kind provider, setup/teardown funcs | Apache-2.0 |
| podsmith | fluent `Manifest[T]` builders, ExitStack-based `Session` cleanup registry, pytest fixtures (`podsmith_cluster`, `podsmith_namespace`) | MIT |
| pytest-kubernetes | provider abstraction (kind/k3d/minikube/external), `k8s` fixture, CLI options `--k8s-provider`, `--k8s-kubeconfig` | Apache-2.0 |
| ctlptl | declarative cluster + local registry YAML; kind registry wiring | Apache-2.0 |
| ClusterLoader2 | measurement definitions (PodStartupLatency, SLOs), test config phases | Apache-2.0 |
| SimKube | record/replay split (tracer vs driver), webhook that retargets pods to virtual nodes, `.sktrace` msgpack v3 format | MIT |
| kubernetes-sigs/scheduler-library (exists; v0.2.0-alpha4, 2026-10-15) | `ClusterSnapshot`, `SchedulingSimulator` (`CanSchedulePod`, `SchedulePods`, `ScheduleWorkload`, `PreemptPods`), out-of-tree plugin registry — candidate future offline backend (Go) | Apache-2.0 |
| kube-scheduler-simulator | per-plugin filter/score result annotations, snapshot import/export UX | Apache-2.0 |
| IBM ado | "Discovery Space", operations/operators/actuators for campaign-style parameter sweeps (`pip install ado-core`) | MIT |
| EnOSlib | provider abstraction, roles, separation of deploy vs experiment | GPL-3.0 (no code reuse) |
| Kiso (pegasus-isi/kiso) | experiment-manager lifecycle on EnOSlib, YAML experiment schema | Apache-2.0 |
| CODEF (Eclipse GitLab project 5181) | Docker-only bootstrap, kind + Ansible + Prometheus, declarative cloud-edge scenarios | Apache-2.0 |
| iDynamics | per-benchmark layout `benchmarks/<name>/{adapter,scripts/deploy,run_load,collect_metrics,reproduce}.sh` for microservice experiments | none (ideas only) |
| k8s-gpu-scheduler-lab | three fragmentation definitions, "stranded gang GPU-hours", explicit `verified = true/false` per integration, honest `docs/limitations.md`. Only default kube-scheduler (K0) + in-process baselines are verified; Kueue/Volcano scripts exist but unverified; KAI has no code | MIT |

## Candidate implementation references (legal reuse possible with notice)

| Source | Reusable piece | License | Notes |
|---|---|---|---|
| KWOK `kustomize/stage/pod/general/*.yaml` @v0.8.0 | Stage definitions with per-pod delay annotations | Apache-2.0 | Vendor with notice, or fetch pinned raw URLs |
| KWOK `kustomize/kwokctl/resource/node.yaml` | fake node template (annotations, labels, addresses) | Apache-2.0 | |
| KWOK `kustomize/stage/{node,pod}/chaos` | simulated node NotReady / container failure stages | Apache-2.0 | KWOK-side fault injection |
| sunilmehta-si/k8s-gpu-scheduler-benchmark (v0.6.0, 2026-12-03) | `gpu_sched_bench/kwok.py` node renderer (taint `kwok.x-k8s.io/node=fake:NoSchedule`, `nvidia.com/gpu` capacity, `nvidia.com/gpu.product` labels); `scripts/install-{kueue,volcano,kai}.sh`; `cluster/versions.env` pinning; fleets `lab-32`, `mixed-256`, `dc-1024` | MIT | Closest prior art; pins kind v0.33.0, kindest/node v1.37.0, KWOK v0.8.0, Kueue v0.20.6, Volcano v1.16.0, KAI 0.19.0 |
| NVIDIA/knavigator | `charts/virtual-nodes` (node types e.g. dgxa100.80g/dgxh100 with `nvidia.com/gpu: 8`); `scripts/schedulers/{kueue,volcano,kai,yunikorn,...}.sh`; `resources/benchmarks/{gang-scheduling,mixed,nwtopo,scale-trace,scaling}/workflows` + per-scheduler templates; `charts/overrides/kwok/pod-complete.yaml` | Apache-2.0 | Scenario definitions reusable with NOTICE |
| Volcano `benchmark/` @v1.16.1 | kind + KWOK node script, vcjob template with kwok toleration | Apache-2.0 | |
| KAI `hack/setup-e2e-cluster.sh`, `hack/setup-scale-test-env.sh` | kind + fake-gpu-operator values; KWOK scale-test recipe | Apache-2.0 | |
| run-ai/fake-gpu-operator v0.2.1 | fake `nvidia.com/gpu` device plugin (real kind nodes), KWOK device/DRA plugins (`cmd/kwok-gpu-device-plugin`, `cmd/kwok-dra-plugin`) | MIT | Optional GPU realism; exact KWOK capacity mechanism unverified |
| fortio `periodic`, `fhttp`, `stats` structs | JSON result schema for parser | Apache-2.0 | Parse only; no code copy needed |
