# ADR 0005: Isolated kubeconfigs, loopback-only managed clusters, ownership labels

Status: accepted

Context: developer machines often have production contexts in ~/.kube/config. kwokctl by default
merges a context into the user's kubeconfig and makes it current.

Decision: per-environment kubeconfig under KUBEREP_HOME; refuse the default kubeconfig paths;
managed environments must use loopback API servers; kwokctl runs with `--kubeconfig ""` and
KWOK_WORKDIR inside the env dir, with a checksum guard on the default kubeconfig; clusters are
prefixed `kuberep-`; created objects carry `kuberep.dev/owned-by=kuberep`. `existing` clusters are
opt-in (`--allow-existing`), never destroyed and never re-topologized.
