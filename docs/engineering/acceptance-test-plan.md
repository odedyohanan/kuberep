# Acceptance test plan (black-box)

Owner: Agent I (QA / independent verification). Source of truth: the product specification
(`initial-prompt.md` sections 16, 23-28, 31, 32 A-J, 33, 41, 42) - **not** the implementation.

## Principles

* Tests exercise only public surfaces: `kuberep` CLI (subprocess; exit codes + stdout/stderr),
  the public Python API (`import kuberep` in a subprocess), artifact files, and Kubernetes API state
  read with `kubectl --kubeconfig $(kuberep kubeconfig -e ENV)`.
* Every test runs with its own `KUBEREP_HOME` (tmp dir) and a **fake** `KUBECONFIG` holding a fake
  remote "production" context. `KUBEREP_EXTRA_CA_FILE` is passed through from the caller.
* Environment names end in `-i`; every env a test creates is destroyed in a finalizer
  (`kuberep down -y -e NAME`). If `down` leaks containers, the test fails **and** a last-resort
  cleanup (kwokctl/kind delete of `kuberep-<name>-i` only, with a throw-away kubeconfig) keeps the
  shared docker host clean.
* At most one cluster exists at a time (module-scoped fixtures; tests are serial).
* Feature gating is by CLI introspection only (`kuberep catalog list --json`,
  `kuberep catalog list stacks --json`, `kuberep --help`). Missing features **skip** with the reason;
  mandatory first-release profiles that are missing are reported as **xfail** (not silently skipped).
* Run: `.venv/bin/pytest -m acceptance tests/acceptance` (the default `addopts` excludes them).

## Shared artifact assertions (`conftest.assert_result_artifacts`)

| Spec requirement | Assertion |
|---|---|
| 28 machine-readable results | `summary.json`, `metrics.json` parse as JSON |
| 28 recorded inputs | `effective-config.yaml` or `manifest.*`; non-empty `workload.jsonl` |
| 28 raw observations | `events.jsonl` exists |
| 28 version/provenance | `environment.json` or `dependency-versions.json` |
| 27 provenance on metrics | every metric has `provenance` in {measured, derived, simulated, estimated, unavailable} and a `source`; `unavailable` metrics carry no value |
| 27 never report simulated requests as measured utilization | on virtual nodes, no `*utilization*` / `*cpu_usage*` / `*gpu_usage*` metric is `measured` |
| 27 synthetic completion != real execution | on virtual nodes, completion/makespan/duration metrics are `simulated` (or `derived` with a simulation note) |

## Requirement -> test -> verification

| Spec | Requirement | Test id(s) | How verified |
|---|---|---|---|
| 32.A.1 | install from clean checkout | `test_a_fresh_install::fresh_install`, `test_a1_*` | `git archive HEAD` into tmp, `uv venv` + `uv pip install .`; CLI help, `import kuberep`, catalog data shipped in the wheel |
| 32.A.2 | diagnostics | `test_a2_doctor_human_and_json`, `test_a2_doctor_reports_missing_prerequisites` | exit code agrees with `ok`; empty `PATH` -> non-zero, `docker.found=false` |
| 32.A.3/16 | list profiles + statuses | `test_a3_*` | statuses in spec set; all 5 kinds listable; mandatory first-release profiles (xfail if missing) |
| 32.A.4/16 | inspect profile, versioned schema | `test_a4_catalog_show_*`, `test_a4_json_schema_exported` | backend/topology/scenarios/limitations present, `apiVersion v1alpha1`; JSON Schema for 5 kinds |
| 16 | do not advertise broken profiles | `test_a4_catalog_validate_passes` | `kuberep catalog validate` exit 0 |
| 32.A.5/23 | validate experiment | `test_a5_validate_valid_experiment`, `test_a5_validate_spec23_example_shape` | exit 0, `ok: true`, no env state created; spec-23 sample never tracebacks |
| 23/25 | clear validation errors, exit 2 | `test_a5_validate_invalid_experiment[24 cases]`, `test_a5_validate_missing_file`, `test_a5_validate_json_errors_are_machine_readable` | exit code 2, message names the offending field/value, no traceback, nothing provisioned; `--json` errors are JSON |
| 23/25 | effective config / dry-run | `test_a5_effective_configuration_export`, `test_a5_up_dry_run_rejects_what_validate_rejects` | override visible, no state; dry-run applies same checks as validate |
| 32.B | operator dev loop | `test_b_operator_lifecycle` | real nodes; `kuberep deploy` example operator; CR gets `.status`; patch -> `observedGeneration` converges; `kuberep test`; diagnostics include logs |
| 32.B | deploy w/o env | `test_b_deploy_without_env_fails` | non-zero, no traceback |
| 32.C.1 | KWOK env | `test_c1_status_reports_ready_kwok_env` | `status --json`: backend kwok, ready, `virtual-nodes` capability |
| 32.C.2 | configurable virtual topology | `test_c2_configurable_virtual_topology` | `-t fleet.count=12` -> exactly 12 Ready `kwok.x-k8s.io/node=fake` nodes |
| 32.C.3-5 | submit, real scheduling, metrics | `test_c3_c4_c5_run_observe_and_collect`, `test_c4_live_api_state_shows_bindings` | artifacts; scheduling-latency (measured/derived) + placement metrics; 20 jobs in `workload.jsonl`; `Scheduled` events; pending metric under resource exhaustion |
| 32.C.6 | cleanup | `test_c6_run_cleanup_leaves_no_run_objects`, module finalizer | no `kuberep.dev/run` objects; `down` leaves no containers |
| 4.5 | reproducibility | `test_c6_seed_reproducible_inputs` | same seed -> byte-identical `workload.jsonl` |
| 32.D | stack comparison | `test_d_*` | `compare --stacks default,volcano,kueue`; per-stack artifacts; identical canonical inputs; gang/admission semantics explained; switch strategy recorded; unknown stack -> exit 2 |
| 32.E | virtual GPU | `test_e1_*`, `test_e2_to_e5_gpu_scenario[mixed-gpu-jobs,gpu-fragmentation]` | heterogeneous `nvidia.com/gpu` only on fake nodes; allocation + fragmentation metrics, never utilization; pending + placement reported; summary says simulated |
| 32.E/27 | GPU scenario on CPU profile | `test_e_gpu_scenario_rejected_on_cpu_only_profile` | `validate` exit 2 |
| 32.F | real networking | `test_f_real_requests_measured`, `test_f_network_profile_uses_real_backend` | kind/hybrid backend; p50/p95/p99 measured; successes > 0; error count |
| 32.F/17 | network scenario on KWOK rejected | `test_f_network_scenario_on_kwok_profile_rejected` | `validate` exit 2 naming capability |
| 32.G | workload replay | `test_g1_g2_*`, `test_g2_invalid_trace_rejected`, `test_g3_to_g6_replay_is_reproducible` | `traces list/inspect` (licence/source), invalid trace exit 2, replay twice -> identical inputs, monotonic arrivals, trace id recorded |
| 32.H | invalid configuration | `test_h_invalid_configuration_exit_code`, `test_h_run_experiment_yaml_with_conflicting_scenario_flag` | exit 2; ambiguous CLI rejected |
| 32.H | missing prerequisites | `test_h_missing_prerequisites_up_fails_fast` | empty PATH -> `up` fails naming the tool, no kubeconfig created |
| 32.H | unavailable container runtime | `test_h_unavailable_container_runtime` | shimmed `docker` failing -> doctor non-zero, `up` fails |
| 32.H | unsupported platform | `test_h_unsupported_platform_reported` | doctor's `platform_validated` consistent with profiles' `platforms_validated` |
| 32.H | failed readiness / partial failure cleanup | `test_h_failed_readiness_cleans_up`, `test_i_failed_up_leaves_no_infrastructure` | impossible k8s version -> non-zero, no containers |
| 32.H | timeout, interrupt | `test_h_timeout_and_interrupt` | `--timeout 3` -> non-zero, summary says timeout, no run objects; SIGINT -> non-zero, cleaned, env still ready |
| 32.H | failed component install | `test_h_failed_component_installation` | unknown component -> non-zero; env still usable |
| 24 | structured exceptions | `test_h_python_api_structured_exceptions` | `KubeREPError` subclasses for unknown profile and capability mismatch |
| 25 | commands without env | `test_h_commands_without_env_fail_nonzero` | 10 commands: non-zero + actionable hint |
| 32.I | default kubeconfig untouched | `test_i_full_lifecycle_does_not_touch_default_kubeconfig` | fake `HOME` + `KUBECONFIG` (fake remote ctx); up/run/reset/down; byte-identical, no new files/contexts |
| 32.I | isolated / loopback | same | env kubeconfig under `KUBEREP_HOME`, all servers loopback |
| 32.I | cleanup does not delete unrelated | same | namespace, configmaps (default + other ns) and unlabelled PriorityClass survive run + reset |
| 32.I | destructive ops scoped | `test_i_down_unknown_env_is_scoped`, second `down` in lifecycle test, `test_i_env_name_rejected_or_namespaced`, `test_i_same_env_name_in_other_kuberep_home_does_not_adopt_or_destroy` | non-zero, no traceback; path-traversal names rejected; other home cannot destroy a cluster it does not own |
| 26 | existing clusters opt-in | `test_i_existing_cluster_requires_opt_in`, `test_i_existing_remote_cluster_with_opt_in_is_not_modified` | no `--allow-existing` -> refused; with it, remote fake fails cleanly, kubeconfig unchanged |
| 26 | never use current context | `test_i_kubeconfig_env_var_is_never_used_as_target` | reset/run/stack/logs with only a prod `KUBECONFIG` -> refused |
| 32.J/36 | README quick start | `test_j_readme_exists_and_covers_quick_start`, `test_j_readme_commands_exist_in_cli`, `test_j_readme_profiles_exist`, `test_j_readme_walkthrough` | README covers install/up/run/reset/down/results; documented commands + profiles exist; quick start executed verbatim (isolated, `-i` env) |
| 41 | docs describe real features | `test_j_python_deploy_backing_module_exists` | `Lab.deploy` docstring's `kuberep.deploy` is importable |

## Not covered yet (gaps)

* `kuberep test` semantics beyond exit code (needs the operator-dev deliverable).
* Hybrid-backend memory ceilings on the 16 GB shared VM (resource-management, spec 35).
* Resume after host restart (`stop`/`start` is exercised manually only - see evidence round 1).
