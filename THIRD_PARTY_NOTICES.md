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
- Full license text: https://www.apache.org/licenses/LICENSE-2.0
