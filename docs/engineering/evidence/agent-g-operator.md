# Evidence - Agent G: operator-dev / controller-dev, deploy, reconciliation scenarios, SDK, pytest plugin

Date: 2026-12-04. Host: macOS arm64, Colima Docker VM (8 CPU / 16 GiB, docker 29.5, legacy builder,
no buildx), kind v0.33.0 (node image kindest/node v1.37.0), Python 3.11 venv. The Docker VM was
shared with five other agents running clusters at the same time. Setup:

```bash
uv venv -q -p 3.11 .venv && uv pip install -q -e '.[dev]'
export KUBEREP_HOME="$PWD/.kuberep" KUBEREP_EXTRA_CA_FILE=<pem of the local TLS-intercepting proxy>
```

Paths below are shortened to `$KUBEREP_HOME`. Nothing here was run against any cluster other than
the `kuberep-*-g` kind clusters created for this work; every one was destroyed afterwards.

## 1. Unit tests and lint

```
$ .venv/bin/pytest -q
46 passed, 3 deselected
$ .venv/bin/ruff check src/kuberep/deploy.py src/kuberep/scenarios/reconciliation.py \
    src/kuberep/cli_dev.py src/kuberep/pytest_plugin.py tests examples
All checks passed!
```

(`ruff check src tests` over the whole tree reports 12 pre-existing findings in files outside this
work - backends, cli.py, compare.py, config.py, lab.py `up()`, scheduling, state.py, topology.py.)

## 2. Acceptance B integration tests (real kind clusters, sequential, one at a time)

```
$ KUBEREP_IT_SUFFIX=-g .venv/bin/pytest -m integration tests/integration/test_operator_dev.py -v --durations=0
tests/integration/test_operator_dev.py::test_operator_dev_cli PASSED
tests/integration/test_operator_dev.py::test_operator_dev_python PASSED
tests/integration/test_operator_dev.py::test_python_example_script PASSED
59.41s call     test_operator_dev_cli
54.42s call     test_operator_dev_python
45.22s call     test_python_example_script
3 passed in 159.07s
```

What they check: `up` -> `deploy` (image ID, manifest sha256, objects) -> `run controller-reconciliation`
(succeeded, measured latencies, reconcile/error counts from logs, controller logs in `logs/`,
`deployed` record in `dependency-versions.json`) -> `kuberep test` exit 0 -> a failing inline
definition makes `kuberep test` exit 1 -> `diagnostics` -> `undeploy` (CRD and owned objects gone) ->
`down` (cluster and env gone). Python: `with Lab(profile="operator-dev")`, deploy, both controller
scenarios, `lab.test()`, `assert_success()` raising `ExperimentError` naming the failing step with
`diagnostics/` written; cluster gone after the `with` block. Example script `examples/python/operator_dev.py`
runs to `status=succeeded`.

## 3. controller-dev profile, recorded CLI session

```
$ kuberep up controller-dev --name ctl-g
name: ctl-g
profile: controller-dev
backend: kind
status: ready
nodes: {total: 1, virtual: 0}
kubernetes_server: v1.37.0
[exit=0 wall=28s]
$ kuberep deploy ./examples/operator -e ctl-g
deployed greeting-operator to environment 'ctl-g' (namespace greeting-system) in 5.0s
  image:     kuberep.local/greeting-operator:sha-8cae7ce40036  (sha256:8cae7ce40036...)  build 0.12s, kind load 0.93s
  manifests: $KUBEREP_HOME/envs/ctl-g/deployments/greeting-operator/rendered  sha256 7121d22b65d906a1...
  objects:   CustomResourceDefinition/greetings.demo.kuberep.dev, ServiceAccount/greeting-operator, ClusterRole/greeting-operator, ClusterRoleBinding/greeting-operator, Deployment/greeting-operator
  next:      kuberep test   (scenarios: controller-reconciliation)
[exit=0 wall=6s]
$ kuberep run --scenario controller-reconciliation -e ctl-g --results .kuberep/results
experiment 20261204-103711-controller-reconciliation-7dd85e
  scenario=controller-reconciliation profile=controller-dev stack=- status=succeeded
  reconcile_latency_s                p50=0.0189 p95=0.0436 max=0.0436 (n=4)           s     [measured]
  create_convergence_s               p50=0.0436 p95=0.0436 max=0.0436 (n=1)           s     [measured]
  update_convergence_s               p50=0.0189 p95=0.0306 max=0.0306 (n=3)           s     [measured]
  self_heal_s                        p50=0.0152 p95=0.0195 max=0.0195 (n=2)           s     [measured]
  error_report_latency_s             p50=0.0178 p95=0.0178 max=0.0178 (n=1)           s     [measured]
  garbage_collection_s               p50=3.7545 p95=3.7545 max=3.7545 (n=1)           s     [measured]
  controller_recovery_s              p50=1.1958 p95=1.1958 max=1.1958 (n=1)           s     [measured]
  catch_up_convergence_s             None                                             s     [unavailable]
  steps_passed                       9                                                      [measured]
  steps_total                        9                                                      [measured]
  controller_container_restarts      0                                                      [measured]
  reconcile_count                    14                                                     [measured]
  reconcile_error_count              2                                                      [measured]
  controller_reconcile_duration_s    p50=0.0068 p95=0.0226 max=0.0226 (n=14)          s     [measured]
[exit=0 wall=7s]
$ kuberep run --scenario controller-restart-recovery -e ctl-g --results .kuberep/results
  scenario=controller-restart-recovery profile=controller-dev stack=- status=succeeded
  reconcile_latency_s                p50=0.0201 p95=0.0219 max=0.0219 (n=2)           s     [measured]
  garbage_collection_s               p50=0.0175 p95=0.0175 max=0.0175 (n=1)           s     [measured]
  controller_recovery_s              p50=0.8909 p95=1.3111 max=1.3111 (n=2)           s     [measured]
  catch_up_convergence_s             p50=0.8998 p95=0.8998 max=0.8998 (n=1)           s     [measured]
  steps_passed                       7 / steps_total 7;  reconcile_count 8;  reconcile_error_count 0
[exit=0 wall=8s]
$ kuberep test -e ctl-g --results .kuberep/results
  scenario=controller-reconciliation profile=controller-dev stack=- status=succeeded
  reconcile_latency_s                p50=0.0175 p95=0.0186 max=0.0186 (n=4)           s     [measured]
  garbage_collection_s               p50=0.0037 ...;  controller_recovery_s 1.001;  steps 9/9
1/1 scenario runs succeeded
[exit=0 wall=3s]
$ kuberep undeploy greeting-operator -e ctl-g
undeployed greeting-operator (5 objects) in 5.34s
[exit=0 wall=6s]
$ kuberep down -e ctl-g -y
environment 'ctl-g' destroyed
[exit=0 wall=1s]
$ kind get clusters          # only another agent's cluster remains
kuberep-gpu-d
```

The same sequence was run earlier on `operator-dev` (`--name op-g`) with the same results
(reconcile_latency p50 0.0174 s with 10 ms polling; 0.0663 s with the earlier 50 ms default, which is
why the default poll interval became 10 ms and steps now also record `latency_lower_bound_s`).

## 4. Measured numbers (example operator, single-node kind, laptop)

| metric | observed range over the recorded runs (op-g and ctl-g) | note |
|---|---|---|
| reconcile_latency_s (create/patch -> converged) | p50 0.017-0.020 s | upper bound; poll 10 ms; controller-side reconcile itself p50 5-7 ms |
| self_heal_s | 0.015-0.023 s | delete or tamper the owned ConfigMap |
| error_report_latency_s | 0.016-0.018 s | invalid spec -> status.error |
| garbage_collection_s | 0.004-0.065 s, one outlier 3.75 s | Kubernetes GC controller (background propagation) - real variance |
| controller_recovery_s | 0.89-1.68 s | pod deleted -> new pod Ready (readiness = informers synced) |
| catch_up_convergence_s | 0.90-0.99 s | scale 0 -> change spec -> scale 1 -> converged |
| kind node memory | ~640 MiB | `docker stats`, operator running |
| `kuberep up operator-dev` | ~28 s | node image cached |
| first deploy / redeploy | ~6 s / ~2-5 s | build (cached) + kind load + apply + ready |

## 5. Failure handling observed

* Wrong expectation (`definition_file` with a wrong message, `step_timeout_s=3`): run `failed` with
  `step 'modify' (patch) failed: timed out after 3s; unmet: ConfigMap/greeting-hello data.message:
  expected 'Wrong!', got 'Hi, World!'`, `kuberep test` exit 1, `diagnostics/` written, test object
  cleaned up.
* `kuberep undeploy` of an unknown component / `kuberep test` with nothing deployed: exit 2 with hints.
* Host problem hit during this work: the shared Docker VM ran out of inotify instances. Symptoms:
  `kind create cluster` failing with `could not find a log line that matches "Reached target
  .*Multi-User System.*"` and, in clusters that did start, kube-proxy crash-looping with
  `fsnotify watcher init: too many open files`, so the controller could not reach the API Service IP
  and the deploy readiness wait timed out. Changes made in response: `deploy` now first waits for
  CoreDNS (cluster service networking) and, if kube-proxy logs show "too many open files", says so
  with the fix (fewer clusters / raise `fs.inotify.max_user_instances`); deploy failure diagnostics
  are written under the results directory so they survive `down`; pods carry
  `kuberep.dev/component=<name>` so the `kuberep logs -l` hint works. The example controller retries
  and recovered by itself once kube-proxy was up. VM sysctls were not changed (shared host).

## 6. Not validated

* Chainsaw (not installed; deliberately not integrated - see docs/profiles/operator-dev.md).
* `manifests.kustomize` path against a real cluster (unit-tested parsing only; `kubectl kustomize`
  not executed).
* Linux/amd64 hosts; the example base image is multi-arch by registry manifest, not executed on amd64.
* The `kuberep_lab` fixture creating a real cluster from a third-party test suite (only the
  skip-without-Docker path and option registration are tested).
