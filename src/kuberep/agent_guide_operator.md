# KubeREP: the local cluster for this controller

Use KubeREP, not hand-written kind/kubectl setup scripts. It never touches ~/.kube/config.

## Inner loop
1. Once: `kuberep up operator-dev --name dev` (one kind node, about 1 min). Keep `dev` between tasks
   and sessions; `kuberep status --all` lists environments.
2. No `kuberep-component.yaml` next to the code? `kuberep init DIR` writes one from the manifests.
3. After each change, one call: `kuberep deploy DIR -e dev && kuberep test -e dev`. Deploy builds the
   image, loads it into kind, applies CRDs and manifests into the component's namespace and waits
   until ready; test runs the component's declared test, if it has one.
4. Look: `kubectl --kubeconfig "$(kuberep kubeconfig -e dev)" ...` (exporting KUBECONFIG to it works too).
5. Addons: `kuberep component install NAME -e dev` (kueue, volcano, kai-scheduler, observability):
   pinned versions, checked ready. Behind a TLS-intercepting proxy, set
   `KUBEREP_EXTRA_CA_FILE=<ca.pem>` before `kuberep up`.

## Rules
- `deploy` rewrites only container `image:` fields whose repository is `spec.image.repository`. An
  image named elsewhere (an env var, a ConfigMap) is not rewritten: reuse that repository's built
  image, for example by reading the controller pod's own image.
- `kuberep verify -e dev`, `kuberep doctor` and `kuberep diagnostics -e dev -o DIR` are for failures.
- Errors print `error:` and a `hint:`: follow the hint. Exit codes: 0 ok, 1 failure, 2 invalid
  configuration, 3 missing tool, 4 refused for safety.
- `kuberep test` writes ./results/ (artifacts, not code). Done for the day: `kuberep down -e dev -y`.
