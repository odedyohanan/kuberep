# greeting-operator

A small Kubernetes controller (Python standard library only). It reconciles `Greeting` objects
(`demo.kuberep.dev/v1alpha1`) into an owned ConfigMap:

```
Greeting hello            spec: {name: World, greeting: Hello}
  └─ ConfigMap greeting-hello   data: {message: "Hello, World!", observedGeneration: "1"}
status: {ready: true, observedGeneration: 1, configMap: greeting-hello, message: "Hello, World!"}
```

| file | content |
|---|---|
| `controller.py` | the controller |
| `Dockerfile` | the image (no package installs; builds offline) |
| `config/crd.yaml` | the `greetings.demo.kuberep.dev` CRD |
| `config/rbac.yaml` | ServiceAccount, ClusterRole and binding |
| `config/deployment.yaml` | the controller Deployment (namespace `greeting-system`, image `kuberep.local/greeting-operator`) |
| `samples/greeting-sample.yaml` | an example Greeting |

The controller logs one line per reconcile: `reconcile NS/NAME generation=G result=ok|error ...`.
