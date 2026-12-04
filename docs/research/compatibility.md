# Platform Compatibility (macOS ARM64 / Linux ARM64 / Linux AMD64)

KubeREP — Kubernetes Reproducible Experimentation Platform. Observed 2026-12-04.

Verification levels:
- **V-run**: executed locally on macOS ARM64 (only `--help`/`version` level; no clusters were created by this research).
- **V-reg**: image manifest list inspected with `docker manifest inspect` (shows platforms published, not that the software works).
- **V-assets**: release asset for that OS/arch exists.
- **Claimed**: stated by upstream docs, not checked.
- **Unverified**.

## Container images

| Image (tag) | linux/amd64 | linux/arm64 | Level |
|---|---|---|---|
| kindest/node:v1.37.0, v1.36.1 | ✓ | ✓ | V-reg |
| registry.k8s.io/kwok/kwok:v0.8.0 | ✓ | ✓ | V-reg |
| registry.k8s.io/kube-{apiserver,controller-manager,scheduler}:v1.36.1, etcd:3.6.10-0 | ✓ | ✓ | V-reg |
| volcanosh/vc-{scheduler,controller-manager,webhook-manager}:v1.16.1 | ✓ | ✓ | V-reg |
| registry.k8s.io/kueue/kueue:v0.21.0 | ✓ | ✓ | V-reg |
| ghcr.io/kai-scheduler/kai-scheduler/{scheduler,operator,binder,podgrouper,admission}:v0.19.1 | ✓ | ✓ | V-reg |
| ghcr.io/chaos-mesh/{chaos-mesh,chaos-daemon,chaos-dashboard}:v2.8.9 | ✓ | ✓ | V-reg |
| cr.chaos-mesh.dev/* (new chart default registry) | ? | ? | Unverified (proxy blocked) |
| fortio/fortio:1.77.0 | ✓ | ✓ | V-reg |
| quay.io/kube-burner/kube-burner:v2.9.0 | ✓ | ✓ | V-reg |
| networkstatic/iperf3:latest (third-party) | ✓ | ✓ | V-reg |
| grafana/k6:latest, locustio/locust:latest | ✓ | ✓ | V-reg |
| quay.io/appliedcomputing/sk-{ctrl,driver,tracer}:v2.7.1 (SimKube) | ✓ | **✗** | V-reg (amd64 only) |
| rancher/k3s:latest (testcontainers K3s) | ✓ | ✓ | Docker Hub tag metadata |
| prom/prometheus, jaeger, metrics-server (kwokctl optional) | ? | ? | Unverified |

## Host binaries

| Tool | darwin/arm64 | linux/arm64 | linux/amd64 | Level |
|---|---|---|---|---|
| kind v0.33.0 | ✓ | ✓ (claimed) | ✓ (claimed) | V-run (darwin/arm64) |
| kwokctl/kwok v0.8.0 | ✓ | ✓ | ✓ | V-run + V-assets |
| helm v4.2.3 | ✓ | claimed | claimed | V-run |
| kubectl v1.36.3 | ✓ | claimed | claimed | V-run |
| kube-burner v2.9.0 | ✓ | ✓ | ✓ | V-assets |
| envtest binaries v1.37.0 | ✓ | ✓ | ✓ | V-assets |
| fortio CLI | ✗ (Linux-only assets; run in container) | ✓ | ✓ | V-assets |
| skctl (SimKube) | build from source (cargo) | same | same | V-assets (none published) |
| containerlab | ✗ (needs Linux VM) | ✓ | ✓ | V-assets + docs |

## Platform notes

### macOS ARM64 (Docker Desktop or similar Linux VM)
- All core components (kind, KWOK, Volcano, Kueue, KAI, Chaos Mesh, fortio) publish arm64 images → no emulation needed. **Not yet verified by running clusters** (other agents own that).
- kwokctl default fake node template sets label `kubernetes.io/arch: amd64` regardless of host — fake nodes are metadata, so this only matters for workloads with arch affinity (V-run of template source).
- Docker Desktop VM memory/CPU caps bound real kind clusters; KWOK nodes cost only apiserver/etcd memory.
- NetworkChaos needs `sch_netem` in the Linux VM kernel: reported missing in Docker Desktop 4.26.1 (docker/for-mac#7138), reportedly fixed in 4.27 — **unverified for current versions**; preflight required.
- `localhost` port mapping from kind/kwokctl containers works through Docker Desktop (standard; claimed).
- Python wheels: pydantic-core and numpy publish macOS arm64 wheels (claimed by PyPI; not checked per-file).

### Linux ARM64
- Same images as above. kind/kwokctl/kube-burner arm64 binaries exist. Not executed here.
- Containerlab is natively supported (Linux), but most network OS images are amd64-only (containerlab docs).

### Linux AMD64
- Reference platform for most upstreams (CI). All listed components available; SimKube only usable here (amd64 images).

## Kubernetes version compatibility

| Component | Supported / tested k8s | Source |
|---|---|---|
| kind v0.33.0 | images 1.34.11 … 1.37.0 published | release notes |
| KWOK v0.8.0 | supported_releases: 1.36.1, 1.35.5, 1.34.8, 1.33.12, 1.32.13, … | `supported_releases.txt` |
| Volcano v1.16.1 | HEAD row 1.24–1.36 (no explicit 1.16 row; 1.37 not listed) | README |
| Kueue v0.21.0 | ≥1.35 recommended | installation docs |
| kubernetes client 37.x | 1.37 ✓; ≤1.36 "+-" | client README |
| SimKube | ≥1.30 | docs |

**Recommendation:** default node image `kindest/node:v1.36.4` (pinned digest) for the batch/GPU profiles — the newest version inside every documented range; allow 1.37 opt-in.
