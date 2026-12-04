# Licensing Review

KubeREP — Kubernetes Reproducible Experimentation Platform. Observed 2026-12-04 via `gh api repos/<owner>/<repo> -q .license.spdx_id`, LICENSE files, PyPI metadata and dataset READMEs. This is an engineering summary, not legal advice; Agent J (Security, Dependency, and Licensing Reviewer) should confirm before release.

## Software

| Project | License | Use as dependency | Copy code? | Attribution / notes |
|---|---|---|---|---|
| kind | Apache-2.0 | yes (CLI) | yes | Keep NOTICE/copyright if code copied |
| KWOK | Apache-2.0 | yes | yes — vendoring the general pod Stage YAMLs is allowed | Keep license header + add THIRD_PARTY_NOTICES entry; record source tag v0.8.0 |
| kubernetes (python client) | Apache-2.0 | yes | n/a | — |
| Helm | Apache-2.0 | yes (CLI) | n/a | — |
| Volcano | Apache-2.0 | yes (images/charts) | yes (e.g. example vcjob YAML) | notice if copied |
| Kueue | Apache-2.0 | yes | yes (example YAML) | notice if copied |
| KAI Scheduler | Apache-2.0 | optional | yes | — |
| SimKube | MIT | deferred | yes legally (MIT notice) | **Do not submit any contributions upstream**: README "Copyright and licensing" states the project does not accept contributions generated in whole or part by Copilot or other LLM-based code generation tools. KubeREP is AI-assisted, so no upstream PRs, issues with patches, etc. Reading the format spec and writing an independent reader is fine. |
| kube-burner | Apache-2.0 | optional (binary) | yes | — |
| ClusterLoader2 (perf-tests) | Apache-2.0 | reference | yes | — |
| fortio | Apache-2.0 | optional (image) | yes | — |
| iperf3 | BSD-style (LBNL; GitHub reports NOASSERTION; likely BSD-3-Clause-LBNL — unverified SPDX) | optional (third-party image) | avoid | — |
| k6 | **AGPL-3.0** | rejected | **no** | Network copyleft; do not embed or redistribute |
| Locust | MIT | not selected | yes | — |
| Chaos Mesh | Apache-2.0 | optional | yes | — |
| Containerlab | BSD-3-Clause | deferred | yes | — |
| testcontainers-python | Apache-2.0 | optional dev | yes | — |
| ctlptl, Tilt | Apache-2.0 | reference / rejected | yes | — |
| Skaffold | Apache-2.0 | rejected | — | — |
| Chainsaw | Apache-2.0 | optional dev | — | — |
| e2e-framework, controller-runtime/envtest | Apache-2.0 | reference / optional | yes | — |
| podsmith | MIT | reference | yes | MIT notice if any snippet reused |
| pytest-kubernetes | Apache-2.0 | optional dev | yes | — |
| pydantic, typer, PyYAML, rich, pytest | MIT | yes | — | — |
| numpy | BSD-3-Clause (and bundled others) | optional | — | — |
| k8s-gpu-scheduler-benchmark | MIT | reference | yes, with MIT notice | Highest-value reuse source (KWOK node rendering, install scripts) |
| k8s-gpu-scheduler-lab | MIT | reference | yes, with MIT notice | |
| NVIDIA knavigator | Apache-2.0 | reference | yes (benchmark scenarios/templates) | NOTICE + source commit |
| kubernetes-sigs scheduler-library, kube-scheduler-simulator | Apache-2.0 | reference | yes | — |
| CODEF | Apache-2.0 (LICENSE file; GitLab API license field null) | reference | yes | — |
| IBM ado | MIT | reference | yes | — |
| EnOSlib | **GPL-3.0** | reference only | **no** (would impose GPL on KubeREP) | — |
| Kiso | Apache-2.0 | reference | yes | depends on GPL EnOSlib — do not depend |
| iDynamics | **no license file** (GitHub license null) | reference only | **no** — all rights reserved by default | Re-implement ideas independently |
| fake-gpu-operator | MIT | optional | yes | — |

KubeREP's own repository license: see root `LICENSE` (chosen by the architect). All of the "copy allowed" sources above (Apache-2.0, MIT, BSD) are compatible with a permissive project license; require a `THIRD_PARTY_NOTICES` file listing every vendored file with source URL, tag/commit and license.

## Datasets

| Dataset | License / terms | Redistribute small samples in repo? | Required attribution |
|---|---|---|---|
| Google cluster-data (2011, 2019) | CC-BY 4.0 (README "License" section; GitHub SPDX empty) | **Yes**, with attribution | Cite per README; 2019 trace BigQuery-only |
| Alibaba clusterdata (repo-wide) | README: use "for research or study purpose"; no LICENSE file | **Unclear → no**; fetch on demand | Notify/cite as requested |
| Alibaba cluster-trace-gpu-v2020 | subdirectory LICENSE = CC-BY 4.0 | **Yes**, with attribution | Cite NSDI'22 paper |
| Alibaba cluster-trace-gpu-v2023 | no subdirectory LICENSE (repo terms apply) | **Unclear → no**; on demand only | Cite ATC'23 paper |
| Alibaba microservices v2022 | repo terms | Unclear → no | Cite per README |
| Azure Public Dataset | CC-BY 4.0 (data; `LICENSE`), MIT (`LICENSE-CODE`) | **Yes**, with attribution | Per-dataset paper citation |
| SimKube example traces | MIT | Yes | MIT notice |

Recommendation: bundle **only synthetic fixtures** plus at most a tiny CC-BY excerpt (e.g. first N rows of Google 2011 task_events) with an attribution file; everything else downloads on demand with SHA-256 verification and license/citation shown to the user.
