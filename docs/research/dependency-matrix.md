# Dependency Matrix

KubeREP — Kubernetes Reproducible Experimentation Platform. Observed 2026-12-04 (see `integration-facts.md` for method and sources). "Latest" = GitHub `releases/latest` or PyPI unless stated. ARM64: **[reg]** = verified from registry manifest; **[assets]** = verified from release assets; otherwise "claimed" or "unverified".

Decision vocabulary: RT = Runtime dependency, OPT = Optional integration, DEV = Development or testing dependency, REUSE = Reusable implementation source, REF = Architectural reference, DATA = Experimental data source, DEFER = Deferred candidate, REJ = Rejected candidate.

## A. Infrastructure

| Name | Repo | Purpose | Relevant functionality | License | Maintenance (latest, date) | Platforms | ARM64 | Integration requirements | Runtime deps | Reusable modules | Limitations | Decision | Rationale |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| kind | github.com/kubernetes-sigs/kind | Kubernetes in Docker | real control plane + nodes, multi-node, node labels via config, local registry pattern | Apache-2.0 | v0.33.0, 2026-08-26 | macOS, Linux, Windows | yes: kindest/node v1.36.1/v1.37.0 amd64+arm64 [reg]; local CLI darwin/arm64 | Docker/Podman; always pass `--kubeconfig` | container runtime | config schema (`kind.x-k8s.io/v1alpha4`) | real resources only; Docker Desktop VM limits | RT | Core real-cluster backend; reimplementation forbidden by spec |
| KWOK / kwokctl | github.com/kubernetes-sigs/kwok | fake nodes & pod lifecycle | standalone clusters (kwokctl), in-cluster controller, Stage CRs, fake node heartbeats | Apache-2.0 | v0.8.0, 2026-06-23 | darwin/linux/windows amd64+arm64 [assets] | yes: `registry.k8s.io/kwok/kwok:v0.8.0` amd64+arm64 [reg] | `kwok.yaml` + `stage-fast.yaml`; kwokctl with `--kubeconfig=""` + `KWOK_WORKDIR` | Docker (or binary runtime) | stage YAMLs (general pod stages), node template | no real execution/network; general stages are WIP upstream; jitter gotcha | RT, REUSE (stage YAML) | Only realistic way to simulate hundreds/thousands of nodes locally |
| Kubernetes Python client | github.com/kubernetes-client/python | typed API client | CRUD, watch, dynamic client | Apache-2.0 | 37.0.3, 2026-11-18 | any (pure Python) | n/a | Python ≥3.10 | urllib3, PyYAML, etc. | dynamic client, watch | 37.y "+-" on k8s ≤1.36 (minor gaps) | RT | Spec mandates; avoids shell parsing |
| Helm | github.com/helm/helm | chart installs | install/upgrade/uninstall, values, OCI | Apache-2.0 | v4.3.2, 2026-11-13 (local v4.2.3) | all | yes (local darwin/arm64) | Helm 4 semantics (server-side apply default, `--wait` strategies, `--rollback-on-failure`) | — | — | Helm 3 vs 4 flag differences | RT | Upstream install path for Volcano, KAI, Chaos Mesh |
| kubectl | github.com/kubernetes/kubectl | CLI | `apply --server-side`, `wait`, logs | Apache-2.0 | client v1.36.3 local | all | yes | only with explicit `--kubeconfig` | — | — | text output parsing | RT (diagnostics, `apply -f URL`), prefer client lib | Simplest way to apply upstream multi-doc manifests |

## B. Scheduling

| Name | Repo | Purpose | Relevant functionality | License | Maintenance | Platforms | ARM64 | Integration requirements | Runtime deps | Reusable modules | Limitations | Decision | Rationale |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| kube-scheduler | github.com/kubernetes/kubernetes | default scheduler | profiles, plugins, priority, affinity | Apache-2.0 | ships with node image | — | yes [reg] | `--kube-scheduler-config` (kwokctl) / kubeadm patch (kind) | — | — | — | RT (baseline) | Baseline stack |
| Volcano | github.com/volcano-sh/volcano | batch scheduler + job controller | vcjob, PodGroup gang, Queue, auto `default` queue | Apache-2.0 | v1.16.1, 2026-11-26 | Linux images | yes: vc-scheduler/controller/webhook amd64+arm64 [reg] | Helm chart `volcano` 1.16.1; wait for admission-init job + 3 deployments + smoke job | webhooks (Fail policy) | benchmark/ kwok templates | readiness lag (#6306); CRDs kept on uninstall; k8s 1.37 not in matrix | OPT (first-class profile component) | Spec target; upstream supports KWOK |
| Kueue | github.com/kubernetes-sigs/kueue | admission/quota | ResourceFlavor, ClusterQueue, LocalQueue, Workload conditions | Apache-2.0 | v0.21.0, 2026-11-30 | Linux images | yes: amd64/arm64/ppc64le/s390x [reg] | `manifests.yaml` server-side apply or OCI chart; **v1beta2 only** | pod webhook (Fail) | — | not a scheduler; webhook outage blocks pod creation | OPT (first-class profile component) | Spec target |
| KAI Scheduler | github.com/kai-scheduler/KAI-Scheduler (moved from NVIDIA/) | GPU-oriented scheduler | queues, gang, fractional GPU | Apache-2.0 | v0.19.1, 2026-12-01 | Linux images | yes: scheduler/operator/binder/podgrouper/admission [reg] | OCI chart `ghcr.io/kai-scheduler/kai-scheduler/kai-scheduler` | operator; fake-gpu-operator for GPU realism | e2e kind scripts | KWOK + static GPU capacity unverified | OPT (later phase) | Spec: after baseline |
| scheduler-library | github.com/kubernetes-sigs/scheduler-library | Go in-memory scheduling what-if | ClusterSnapshot, SchedulingSimulator | Apache-2.0 | v0.2.0-alpha4, 2026-10-15 | Go | n/a | Go embedding | — | API design | alpha, Go only | REF, DEFER | Possible future offline backend |
| kube-scheduler-simulator | github.com/kubernetes-sigs/kube-scheduler-simulator | scheduler visualisation | plugin score inspection, snapshot import | Apache-2.0 | simulator/v0.4.0, 2024-11-09; last push 2025-09-21 | containers | unverified | separate web stack | — | — | stale ~14 months | REF, DEFER | Spec: web UI must not be required |

## C. Workload generation / replay

| Name | Repo | Purpose | Relevant functionality | License | Maintenance | Platforms | ARM64 | Integration requirements | Runtime deps | Reusable modules | Limitations | Decision | Rationale |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| SimKube | github.com/acrlabs/simkube | record & replay on KWOK | sk-tracer, sk-ctrl, sk-driver, skctl, `.sktrace` msgpack | MIT | v2.7.1, 2026-11-09 | Linux amd64 images; skctl via cargo | **no**: images amd64-only [reg]; no binaries | cert-manager, prometheus-operator (optional), kustomize, Rust toolchain | as listed | trace format spec, example traces | heavy deps; no upstream AI contributions | REF, DEFER, DATA (example traces) | Not viable as default on macOS ARM64 |
| kube-burner | github.com/kube-burner/kube-burner | API churn/load | jobs/iterations/qps, podLatency w/o Prometheus | Apache-2.0 | v2.9.0, 2026-12-03 | darwin/linux amd64+arm64 [assets]; image multi-arch | yes [assets] | subprocess + JSON output | none | config examples | Go-template config | OPT | Chosen over CL2 |
| ClusterLoader2 | github.com/kubernetes/perf-tests | k8s scalability tests | measurements, SLOs | Apache-2.0 | no releases; active commits (2026-11-29) | build from source | n/a | Go build | Go | measurement definitions | no versioned release | REF | Spec: don't integrate both |
| numpy (generator math) | github.com/numpy/numpy | RNG / distributions | seeded `Generator` | BSD-3-Clause+ | 2.5.5 | all | yes | Python ≥3.12 | — | — | raises Python floor | OPT (or use stdlib `random`) | Native generator can use stdlib to keep 3.11 floor |

## D. Dev / test

| Name | Repo | Purpose | License | Maintenance | ARM64 | Decision | Rationale |
|---|---|---|---|---|---|---|---|
| testcontainers-python | github.com/testcontainers/testcontainers-python | container test deps, K3s module | Apache-2.0 | 4.15.0, 2026-07-24 | k3s images multi-arch (claimed by Docker Hub tag metadata) | DEV (optional), REF | Lifecycle/readiness API reference; K3s is not kind |
| ctlptl | github.com/tilt-dev/ctlptl | declarative kind+registry | Apache-2.0 | v0.9.6, 2026-09-10 | binaries unverified | REF | Copy registry pattern, avoid extra binary |
| Tilt | github.com/tilt-dev/tilt | inner dev loop | Apache-2.0 | v0.37.9, 2026-11-14 | unverified | REJ (as dependency) | Not needed for experiments |
| Skaffold | github.com/GoogleContainerTools/skaffold | build/deploy loop | Apache-2.0 | v2.25.0, 2026-09-16 | unverified | REJ | Duplicates Tilt/Helm |
| Chainsaw | github.com/kyverno/chainsaw | declarative e2e assertions | Apache-2.0 | v0.2.15, 2026-05-06 | unverified | DEV (optional, operator-dev) | Avoid building a test DSL |
| e2e-framework | github.com/kubernetes-sigs/e2e-framework | Go e2e | Apache-2.0 | v0.7.0, 2026-04-21 | n/a | REF | Go-only |
| envtest | github.com/kubernetes-sigs/controller-runtime | apiserver+etcd for tests | Apache-2.0 | controller-runtime v0.25.3; envtest-v1.37.0 | darwin-arm64 binaries [assets] | DEV (optional) | No scheduler/kubelet |
| podsmith | pypi.org/project/podsmith (github.com/kaos/podsmith) | pytest k8s fixtures | MIT | 0.5.2, 2026-02-17, Alpha | pure Python | REF | Immature; `<3.14` cap |
| pytest-kubernetes | pypi.org/project/pytest-kubernetes (github.com/Blueshoe/pytest-kubernetes) | pytest cluster fixtures | Apache-2.0 | 0.9.1, 2026-11-11 | pure Python | DEV (optional), REF | Lightweight; shells out to kind/kubectl |
| pytest | github.com/pytest-dev/pytest | tests | MIT | 9.2.0 | — | DEV | standard |
| pydantic | github.com/pydantic/pydantic | schema validation | MIT | 2.14.4 | wheels incl. arm64 (claimed) | RT | profile schema |
| typer | github.com/fastapi/typer | CLI | MIT | 0.29.3 | pure Python | RT | CLI; Python ≥3.11 |

## E. Networking / fault injection

| Name | Repo | Purpose | License | Maintenance | ARM64 | Limitations | Decision | Rationale |
|---|---|---|---|---|---|---|---|---|
| Chaos Mesh | github.com/chaos-mesh/chaos-mesh | fault injection | Apache-2.0 | v2.8.9, 2026-11-28; active | yes, ghcr images [reg] | real nodes only; netem on Docker Desktop unverified; containerd values required | OPT | Mature, Helm, containerd support |
| fortio | github.com/fortio/fortio | HTTP/gRPC load, JSON results | Apache-2.0 | v1.77.0, 2026-11-18 | yes, image multi-arch [reg] | real pods only | OPT (default traffic tool) | Small, stable JSON |
| iperf3 | github.com/esnet/iperf | throughput | BSD-style (LBNL) | 3.22.1, 2026-11-20 | `networkstatic/iperf3` multi-arch (third-party image) [reg] | third-party image | OPT | Throughput domain |
| k6 | github.com/grafana/k6 | scripted load | AGPL-3.0 | v2.4.0, 2026-11-12 | image multi-arch | AGPL | REJ (as dependency) | License; fortio suffices |
| Locust | github.com/locustio/locust | Python load | MIT | 2.48.0, 2026-12-02 | image multi-arch | master/worker overhead | REJ / DEFER | Heavier than needed |
| Containerlab | github.com/srl-labs/containerlab | network topology labs | BSD-3-Clause | v0.83.0, 2026-11-07 | Linux arm64 only; no darwin build | needs Linux VM on macOS | DEFER, REF | Spec: optional, not prerequisite |
| iDynamics | github.com/Cloudslab/iDynamics | microservice cloud-edge experiments | **none (no LICENSE file)** | last push 2026-10-19 | unverified | no license → no reuse rights | REF (ideas only) | Cannot legally copy code |

## F. Research references

| Name | Repo | License | Maintenance | Reusable | Decision |
|---|---|---|---|---|---|
| k8s-gpu-scheduler-benchmark | github.com/sunilmehta-si/k8s-gpu-scheduler-benchmark | MIT | v0.6.0, 2026-12-03 | KWOK node renderer, per-stack install scripts, version pinning, trace replay | REF, REUSE (with MIT notice) |
| k8s-gpu-scheduler-lab | github.com/Zhanyl-tech/k8s-gpu-scheduler-lab | MIT | no releases; push 2026-11-14 | fragmentation metrics definitions, "verified" flag discipline; only default scheduler path is verified upstream | REF |
| knavigator | github.com/NVIDIA/knavigator | Apache-2.0 | v0.1.0 (2025-01-02); push 2026-12-03 | `charts/virtual-nodes`, per-scheduler install scripts, benchmark workflows | REF, REUSE (scenarios, with notice) |
| CODEF | gitlab.eclipse.org/eclipse-research-labs/codeco-project/.../experimentation-framework | Apache-2.0 (LICENSE file) | activity 2026-10-16 | concepts only | REF |
| IBM ado | github.com/IBM/ado | MIT | 2.4.0, 2026-11-20 | discovery-space / operation concepts | REF |
| EnOSlib | gitlab.inria.fr/discovery/enoslib (GitHub mirror) | GPL-3.0 | 10.9.0, 2026-09-02 | provider/role abstraction ideas | REF (no code reuse) |
| Kiso | github.com/pegasus-isi/kiso | Apache-2.0 | 0.1.0b1, 2026-09-02 | experiment lifecycle concepts | REF |
| fake-gpu-operator | github.com/run-ai/fake-gpu-operator | MIT | v0.2.1, 2026-10-04 | fake `nvidia.com/gpu` device plugin; KWOK components exist | OPT (gpu-scheduling realism, KAI) / DEFER |

## G. Data sources

| Name | Repo | License | Small file | Decision |
|---|---|---|---|---|
| Google cluster-data | github.com/google/cluster-data | CC-BY 4.0 (README) | 2011 task_events part 0 (4.1 MB) | DATA |
| Alibaba clusterdata | github.com/alibaba/clusterdata | repo: research/study use; gpu-v2020 subdir CC-BY 4.0 | gpu-v2023 pod list (575 KB, on-demand only); gpu-v2020 pai_task_table (35.5 MB) | DATA |
| Alibaba microservices v2022 | same repo | research/study use | none < 200 MB | DEFER |
| Azure Public Dataset | github.com/Azure/AzurePublicDataset | CC-BY 4.0 (data), MIT (code) | LLM inference CSV (320 KB) | DATA |
| SimKube examples | github.com/acrlabs/simkube | MIT | 68 KB `.sktrace` | DATA (demo) |
