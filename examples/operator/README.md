# Example: greeting-operator

A deliberately tiny operator used by the `operator-dev` / `controller-dev` profiles and by
KubeREP's acceptance tests.

```
Greeting hello            spec: {name: World, greeting: Hello}
  └─ ConfigMap greeting-hello   data: {message: "Hello, World!", observedGeneration: "1"}   (ownerReference)
status: {ready: true, observedGeneration: 1, configMap: greeting-hello, message: "Hello, World!"}
```

| file | content |
|---|---|
| `controller.py` | the controller (Python standard library only, ~270 lines) |
| `Dockerfile` | `python:3.13-alpine` pinned by multi-arch index digest; copies one file, no package installs |
| `config/crd.yaml` | `greetings.demo.kuberep.dev` (v1alpha1, status subresource, printer columns) |
| `config/rbac.yaml` | ServiceAccount, ClusterRole (greetings read, status/finalizers write, configmaps), binding |
| `config/deployment.yaml` | one replica, readiness `/readyz` (informers synced), liveness `/healthz`, restricted security context |
| `kuberep-component.yaml` | how `kuberep deploy` builds/applies it and how `kuberep test` tests it |
| `test/reconciliation.yaml` | the declarative reconciliation test (suites `default`, `restart-recovery`) |

Behaviour:

* level-triggered: list + watch Greetings and the ConfigMaps it manages; any event enqueues the owning
  Greeting; on start everything is relisted and reconciled (restart recovery, catch-up);
* deleted or edited ConfigMaps are restored (self-healing);
* deleting a Greeting deletes its ConfigMap through Kubernetes garbage collection (ownerReferences);
* an invalid `spec.name` (must start with a letter; letters, spaces, `.`, `'`, `-`) sets
  `status.ready=false` and `status.error` - the controller keeps running;
* one log line per reconcile: `reconcile NS/NAME generation=G result=ok|error ... duration_ms=D`.

Why no client library: the build needs no network access (works behind TLS-intercepting proxies and
offline) and the image stays ~17 MB. Real operators should use the official `kubernetes` client,
kopf, or controller-runtime.

Try it:

```bash
kuberep up operator-dev
kuberep deploy ./examples/operator
kubectl --kubeconfig "$(kuberep kubeconfig)" apply -n default -f - <<'EOF'
apiVersion: demo.kuberep.dev/v1alpha1
kind: Greeting
metadata: {name: hi}
spec: {name: Reader}
EOF
kubectl --kubeconfig "$(kuberep kubeconfig)" get greetings,configmaps -n default
kuberep test            # runs test/reconciliation.yaml (exit 1 on failure)
kuberep down -y
```
