---
name: kuberep
description: Create, verify, reset and destroy local Kubernetes test clusters (KWOK, kind) with KubeREP instead of writing setup scripts. Use when a task needs a Kubernetes cluster, a scheduler stack (Kueue, Volcano, KAI), scheduling experiments or a Parquet dataset of pod placements.
---

# KubeREP: local Kubernetes test environments for agents

Use KubeREP instead of writing kind/kwokctl/helm setup scripts. It creates verified local clusters
(KWOK virtual nodes, kind, or both), installs scheduling stacks, runs seeded workloads, and never
touches ~/.kube/config. Add `--json` to any command for machine-readable output.

## Loop
1. Pick a profile (or write a recipe, below). Supported: `scheduler-large-scale` (KWOK, ~15 s, virtual
   nodes) and `operator-dev` (kind, 1-2 min, real containers; add Kueue/Volcano/KAI as components).
   Others in `kuberep catalog list profiles|scenarios|components` are experimental (status column);
   `kuberep catalog show NAME --kind profile|scenario|component` lists what one can run.
2. `kuberep up PROFILE --name ENV` - create it (KWOK ~15 s, kind ~1-2 min).
3. `kuberep verify -e ENV` - one PASS/FAIL line per check; exit 1 on failure. On FAIL, run the
   `fix:` command it prints, then verify again. Do not debug the cluster by hand first.
4. Use it: `kubectl --kubeconfig "$(kuberep kubeconfig -e ENV)" ...`, or
   `kuberep run -e ENV --scenario NAME --seed N [--smoke] [-p KEY=VALUE]` (`--smoke`: small size;
   results in ./results/<run-id>/). `homogeneous-batch` is the baseline batch scenario.
   `--workload-file W.json` replays your own workload (bare pods, limits, synthetic usage; the
   profile needs `file` in `workload_sources`; format: docs/workloads.md).
5. Between tasks: `kuberep reset -e ENV -y` (keeps the cluster; much faster than recreating).
6. Done: `kuberep down -e ENV -y`. `kuberep status --all` lists environments.

## Controllers and operators you are developing
`kuberep up operator-dev --name dev` (one kind node, ~1 min); keep `dev` between tasks and sessions.
No `kuberep-component.yaml` next to the code? `kuberep init DIR` writes one from the manifests. After
each change, one call: `kuberep deploy DIR -e dev && kuberep test -e dev` (build, kind-load, apply,
wait; then the declared test). `kuberep agent-guide --for operator` is the short guide for such repos.

## Recipes (per project, committed)
Put YAML in `.kuberep/profiles/` at the repository root. KubeREP finds it from any subdirectory.
```yaml
apiVersion: kuberep.dev/v1alpha1
kind: Profile
metadata: {name: my-env, description: What this environment is for}
spec:
  extends: scheduler-large-scale        # any profile from `kuberep catalog list profiles`
  topology: {parameters: {fleet.count: 20}}
  add_components: [observability]       # from `kuberep catalog list components`
  add_collectors: [recorder]            # Parquet dataset per run (needs kuberep[datasets])
```
Check it with `kuberep catalog validate` and `kuberep catalog show my-env`. Lists replace the parent's,
`add_*` appends, and maps merge. Unknown fields are errors.
Control-plane flags (at creation): `control_plane_args: {kube-scheduler: {kube-api-qps: 5000}}`.

## Addons
- Components (`kuberep component install NAME -e ENV`): observability (Prometheus + Grafana next to
  the cluster; URLs in `kuberep status`). On kind/hybrid profiles also kueue, volcano, kai-scheduler
  and chaos-mesh.
- Collectors (in the profile): kubernetes-events, node-inventory, recorder. The recorder writes
  results/<run-id>/dataset/{pod_lifecycle,node_state,scheduling_decisions,jobs,pod_usage}.parquet and
  dataset.yaml. The run's `dataset_pods` metric is the pod count.
- Project Python plugins: `.kuberep/plugins/x.py`, listed in the profile as `plugins: [x.py]`.

## Rules
- KWOK pods never run containers. Their running/finished times are simulated, and results label
  them `synthetic`.
- Exit codes: 0 ok, 1 failure, 2 invalid configuration, 3 missing tool, 4 refused for safety.
  Errors print `error:` and a `hint:`, and with `--json` they are `{ok: false, error, type, hint}`.
- Image pulls fail with x509 behind a TLS-intercepting proxy: set `KUBEREP_EXTRA_CA_FILE=<ca.pem>`.
- `kuberep doctor` checks local tools. `kuberep diagnostics -e ENV -o DIR` collects logs and events.
