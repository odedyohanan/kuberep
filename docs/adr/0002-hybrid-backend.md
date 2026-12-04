# ADR 0002: Hybrid kind + in-cluster KWOK backend for stack experiments

Status: accepted

Context: Volcano and Kueue run controllers/webhooks as pods; standalone kwokctl clusters have no
real nodes to run them. GPU/batch experiments need large virtual fleets.

Decision: `hybrid` = kind cluster (single schedulable control-plane by default) + upstream
`kwok.yaml` controller + vendored node stages and "general" pod stages. Virtual nodes are tainted
`kwok.x-k8s.io/node=fake:NoSchedule`; workloads tolerate it and select `kuberep.dev/node-kind=virtual`.
Standalone `kwok` remains the lightest option for default-scheduler scale experiments.

Validated: gpu-scheduling environment ready in ~45 s on macOS arm64 (Colima, 8 CPU / 16 GB).
