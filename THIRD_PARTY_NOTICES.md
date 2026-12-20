# Third-party notices

KubeREP is MIT licensed (see LICENSE). It redistributes the following third-party files.
Tools and container images that KubeREP *invokes or pulls at runtime* (kind, kwokctl, kubectl,
helm, upstream Helm charts/manifests and their images) are not redistributed; their licenses are
listed in `docs/research/licensing.md`.

## KWOK (Kubernetes WithOut Kubelet) v0.8.0

- Source: https://github.com/kubernetes-sigs/kwok (tag v0.8.0)
- License: Apache License 2.0 - Copyright The Kubernetes Authors.
- Files: `src/kuberep/catalog/vendor/kwok-v0.8.0/`
  - `kwok.yaml`, `stage-fast.yaml`: release assets, unmodified.
  - `stage-node.yaml`: the two Node stages extracted verbatim from `stage-fast.yaml`.
  - `pod-general-*.yaml`: `kustomize/stage/pod/general/*.yaml` at v0.8.0, unmodified.
- Full license text: `src/kuberep/catalog/vendor/kwok-v0.8.0/LICENSE` (copied from the tag).
- `src/kuberep/catalog/kwok/pod-complete-bare.yaml` (KubeREP's own stage) reuses the status template of
  `kustomize/stage/pod/fast/pod-complete.yaml` at v0.8.0; its selector and delay are KubeREP's.

## Bundled trace excerpts (CC BY 4.0)

Two small excerpts of public cluster traces are bundled for offline examples and tests, copied
unmodified (row subsets only). Full attribution, sources, checksums and selection procedure:
`src/kuberep/catalog/traces/NOTICE.md`.

- `src/kuberep/catalog/traces/data/alibaba-gpu-v2020-pai-task-sample.csv` — Alibaba PAI GPU cluster
  trace v2020, © Alibaba Group, CC BY 4.0 (https://creativecommons.org/licenses/by/4.0/).
- `src/kuberep/catalog/traces/data/google-2011-task-events-sample.csv` — Google cluster-usage traces
  (ClusterData2011_2), © Google LLC, CC BY 4.0.

Remote datasets listed in the trace catalog are downloaded only on request
(`kuberep traces fetch`) and are not redistributed.
