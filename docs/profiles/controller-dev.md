# Profile: controller-dev

Status: **experimental**. Infrastructure is identical to [operator-dev](operator-dev.md) on purpose
(spec: "allow shared implementation; do not artificially duplicate infrastructure"): same backend
(`kind`), topology (`single-node-dev`), `kuberep deploy` workflow and `reconciliation` runner. The
profiles differ only in intended use and documentation.

## Purpose

Testing custom controllers of any resource - not only CRD-based operators: controllers that watch
built-in objects (ConfigMaps, Deployments, Services, ...) and mutate or create others. The emphasis
is on behaviour under stress: error handling, restarts, missed events and self-healing.

```bash
kuberep up controller-dev --name ctrl
kuberep deploy ./my-controller -e ctrl
kuberep run -e ctrl --scenario controller-restart-recovery     # restart + stop/modify/start catch-up
kuberep run -e ctrl --scenario controller-reconciliation --param definition_file=./my-controller/test.yaml
kuberep down -e ctrl -y
```

## Testing a controller without CRDs

The object under test can be any kind. Example for a controller that turns annotated ConfigMaps
into Secrets (illustrative - no such controller ships with KubeREP):

```yaml
apiVersion: kuberep.dev/v1alpha1
kind: ReconciliationTest
resource:
  apiVersion: v1
  kind: ConfigMap
  metadata: {name: source, annotations: {example.dev/make-secret: "true"}}
  data: {k: v}
dependents:
  secret: {apiVersion: v1, kind: Secret, name: source-copy}
steps:
  - name: create
    action: create
    expect: [{target: secret, fields: {data.k: {$exists: true}}}]
  - name: restart
    action: restart-controller
  - name: heal
    action: delete-dependent
    target: secret
    expect: [{target: secret}]
  - name: delete
    action: delete
    expect: [{target: secret, exists: false}]
```

## Components, configuration, metrics, resources, limitations

Same as [operator-dev](operator-dev.md): no extra components, no registry (`kind load`), no
Chainsaw. Scenarios: `controller-reconciliation` (suite `default` of the component's test) and
`controller-restart-recovery` (suite `restart-recovery`: restart, then stop the controller, change
the desired state while it is down, start it and measure `catch_up_convergence_s`).

Validation: the same commands and code paths as operator-dev; the controller-dev profile itself was
validated with `kuberep up controller-dev` + the example operator (see the evidence file).
