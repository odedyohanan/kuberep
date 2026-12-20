# Troubleshooting

Start with `kuberep doctor`. For a failed command, re-run it with `-v` and look at the command
journal. For a failed experiment, read `report.md` and `diagnostics/` in its result directory.

Errors are printed as `error: <message>` followed by `hint: <hint>` when KubeREP knows the likely
fix. Exit codes:

| code | meaning |
|---|---|
| 0 | ok |
| 1 | runtime or experiment failure (including a run whose status is not `succeeded`) |
| 2 | invalid configuration (`ConfigError`, `CatalogError`, `CapabilityError`) |
| 3 | missing prerequisite (`PrerequisiteError`; also `kuberep doctor` when the host is not usable) |
| 4 | safety refusal (`SafetyError`) |
| 130 | interrupted (Ctrl-C / SIGTERM) |

Add `--json` to get `{"ok": false, "error": ..., "type": ..., "hint": ...}` on stdout.

## `kuberep doctor`

`kuberep doctor` (or `kuberep doctor --json`) checks the host and exits 3 if it cannot run any
backend. Sections:

| key | contents |
|---|---|
| `host` | `os`, `arch`, `python`, `cpus`, `disk_free_gb`, `platform_validated`. `note` if the test suite has not been run on this OS/arch; `warning: less than 10 GB free disk` |
| `tools` | per tool: `found`, `version`, `needed_for`, `required`. `docker` and `kubectl` are required; `kind` (kind and hybrid backends), `kwokctl` (kwok backend) and `helm` (Volcano / Kueue / Chaos Mesh components) are optional |
| `container_runtime` | `ok`, server version, OS type, architecture, CPUs, `memory_gb`, cgroup version. `warning` below 6 GB: hybrid profiles with Volcano/Kueue may not fit |
| `network` | whether `https://registry.k8s.io/v2/` is reachable |
| `kubeconfig_policy` | reminder that each environment has its own kubeconfig under `KUBEREP_HOME` |
| `backends_available` | `kind`, `hybrid`, `kwok`: true when the runtime is up and the backend's tool is found |
| `ok` | runtime reachable, required tools present, and at least one backend available |

Typical findings:

| doctor says | fix |
|---|---|
| `docker CLI not found` | install Docker Desktop, Colima or another Docker-compatible runtime |
| `container runtime not reachable (start Docker Desktop / colima)` | start it, see [Docker not running](#docker-not-running) |
| `docker info timed out` | the runtime is hung or still starting; restart it |
| tool `found: false` | install it; the hint for each tool is printed when a command needs it (below) |
| `network.error: cannot reach registry.k8s.io (...); image pulls will fail` | fix connectivity or proxy settings |
| `network.warning: registry reachable, but Python TLS verification failed (TLS-intercepting proxy?)...` | see [TLS-intercepting proxy](#images-fail-to-pull-behind-a-tls-intercepting-proxy) |

When a command needs a tool that is missing, it fails with
`required tool '<tool>' not found on PATH` and an install hint, e.g. for `kind`:
`https://kind.sigs.k8s.io/docs/user/quick-start/#installation (e.g. brew install kind)`.

## Docker not running

Every managed backend (kind, kwok, hybrid) checks the runtime before doing anything:

```
error: the Docker-compatible container runtime is not reachable
  hint: start Docker Desktop / `colima start` and retry; check `docker info`
```

Exit code 3. Start the runtime, confirm with `docker info`, and retry. If the runtime was restarted
while environments existed, their node containers are stopped but `kuberep status` may still say
`ready`. Commands that reach the API server then fail with
`hint: the environment's API server is not reachable - is it stopped? (kuberep start)`.
Run `kuberep start` (or `kuberep start -e NAME`).

## Many kind clusters: "too many open files"

Each kind node runs systemd, kubelet and kube-proxy, which use inotify instances inside the
container runtime's VM (or the Linux host). With several kind clusters the default
`fs.inotify.max_user_instances` (often 128) runs out. Symptoms:

- nodes fail to register, or the cluster looks Ready but in-cluster networking does not work;
- kube-proxy crash-loops with `fsnotify watcher init: too many open files`;
- a network or resilience run fails with
  `cluster data plane not ready: ...` and the hint
  `check kubectl -n kube-system logs -l k8s-app=kube-proxy; 'too many open files' means the container VM's fs.inotify.max_user_instances is exhausted (kind known issue)`;
- `kuberep deploy` fails with `cluster networking not ready: ...` and the hint
  `kube-proxy crash-loops with 'too many open files': the container host is out of inotify instances (many kind clusters?). Delete unused clusters or raise fs.inotify.max_user_instances / max_user_watches in the Docker VM, then retry`.

Check with `kuberep logs -n kube-system -l k8s-app=kube-proxy`.

Fixes:

1. Remove environments you no longer need (`kuberep status --all`, then `kuberep down -e NAME -y`).
2. Raise the limits. kind's known-issues page recommends `fs.inotify.max_user_instances=512` (or
   more) and `fs.inotify.max_user_watches=524288`. KubeREP does not change host settings for you.

   Linux host:

   ```bash
   sudo sysctl -w fs.inotify.max_user_instances=512
   sudo sysctl -w fs.inotify.max_user_watches=524288
   # persist: put both lines (without `sudo sysctl -w`) in a file under /etc/sysctl.d/
   ```

   Colima: the setting lives in the Colima VM and is lost when it restarts. Add a `provision` entry
   with `mode: system` (runs as root on every start) to `colima.yaml` (`colima start --edit`, or edit
   the profile's `colima.yaml` under `~/.colima/`):

   ```yaml
   provision:
     - mode: system
       script: |
         sysctl -w fs.inotify.max_user_instances=512
         sysctl -w fs.inotify.max_user_watches=524288
   ```

   Then restart Colima (`colima stop && colima start`). For an immediate, non-persistent change:
   `colima ssh -- sudo sysctl -w fs.inotify.max_user_instances=512`.

   Other runtimes: apply the same sysctls inside the runtime's Linux VM.
3. Recreate affected clusters (`kuberep down -y`, `kuberep up PROFILE`): kube-proxy pods that
   already failed may not recover by themselves.

## Images fail to pull behind a TLS-intercepting proxy

Symptom: pods stay in `ErrImagePull` / `ImagePullBackOff` and their events show
`x509: certificate signed by unknown authority`. Component installs then time out waiting for
readiness. The proxy re-signs TLS traffic with a corporate CA that the kind node images do not
trust ([ADR 0006](adr/0006-image-pull-behind-tls-proxy.md)).

Two places must trust the CA:

1. **Node containerd (kind and hybrid backends).** Set `KUBEREP_EXTRA_CA_FILE` to a PEM file
   before `kuberep up`:

   ```bash
   export KUBEREP_EXTRA_CA_FILE=~/certs/proxy-ca.pem
   kuberep up batch-scheduling
   ```

   After the kind cluster is created, and before the topology and components are applied, KubeREP
   copies the file into every node container as
   `/usr/local/share/ca-certificates/kuberep-extra-ca.crt`, runs `update-ca-certificates` and
   restarts containerd. A `~` in the path is expanded. If the file does not exist the command fails
   with `KUBEREP_EXTRA_CA_FILE does not exist: <file name>`. The step runs on every `kuberep up` of
   a kind or hybrid environment (also when resuming an existing cluster) and is skipped when the
   variable is unset. The `kwok` backend does not use it: its control-plane images are pulled by
   the host runtime.

   For an environment created without the variable, set it and run `kuberep up PROFILE` again
   (same environment name), or recreate the environment.
2. **The host's container runtime.** The kind node image (`kindest/node`), the kwokctl images and the
   base images of `kuberep deploy` builds are pulled by the host runtime. Make its Linux VM trust the
   CA too: Docker Desktop uses the macOS keychain; on Colima, install the CA in the VM's trust store
   (for example from a `provision` script with `mode: system` that copies it into
   `/usr/local/share/ca-certificates/`, runs `update-ca-certificates` and restarts the Docker
   daemon), then restart the VM.

Python downloads (`kuberep traces fetch`) honour `SSL_CERT_FILE` / `SSL_CERT_DIR`, and
`KUBEREP_EXTRA_CA_FILE` is added on top. A TLS failure there reports
`hint: behind a TLS-intercepting proxy set SSL_CERT_FILE or KUBEREP_EXTRA_CA_FILE to a PEM bundle that includes the proxy CA`.

## KWOK port conflicts

The `kwok` backend runs a standalone kwokctl cluster whose API server is published on a host port.
KubeREP asks the OS for a free port on 127.0.0.1, skips ports published by any container (running or
stopped; `docker ps -a`), passes it as `--kube-apiserver-port`, and publishes it on 127.0.0.1 only.
After creation it checks that the kubeconfig points at a port this cluster's API server container
publishes; if not, the environment is refused rather than talking to someone else's cluster.

If `kuberep up` still fails on a port (another process grabbed it between the check and kwokctl's
start), KubeREP destroys the half-created environment; run `kuberep up` again to get another random
port. To see what is holding ports: `docker ps --format '{{.Names}} {{.Ports}}'`. A stopped kwok
environment is started again by kwokctl with its configured port; if another process took that port
meanwhile, free it or recreate the environment (`kuberep down -y`, `kuberep up PROFILE`).

kwokctl state for an environment lives in `~/.kuberep/envs/<env>/kwok/` (KubeREP sets
`KWOK_WORKDIR` there), so plain `kwokctl get clusters` does not list KubeREP clusters. kind and
hybrid environments do not use this mechanism: kind assigns the API server port.

## Stale environments

```bash
kuberep status --all            # name, profile, backend, status, stack for every environment
kuberep verify -e NAME          # one PASS/FAIL line per check (state, api, nodes, components) with a fix
kuberep status -e NAME          # details; `api_error` if the API server does not answer
kuberep down -e NAME -y         # destroy the cluster (if it still exists) and forget the environment
```

Environment status is one of `creating`, `ready`, `stopped`, `failed`, `destroyed`.

- A failed `kuberep up` of a new environment logs
  `environment creation failed; collecting diagnostics and destroying it`, writes
  `~/.kuberep/envs/<env>/failed-diagnostics/` and destroys the cluster. The record stays with status
  `destroyed` so the diagnostics can be read; `kuberep down -e NAME -y` removes it.
- A cluster deleted outside KubeREP (e.g. `kind delete cluster`) still has a record;
  `kuberep down -e NAME -y` tolerates the missing cluster and removes the record.
- Commands without `--env` use `KUBEREP_ENV`, else the only environment that is not destroyed, else
  the one last created with `up`. With several environments, pass `-e NAME`; otherwise you get
  `no environment selected` (`hint: pass --env NAME or run kuberep up PROFILE first`).
- `kuberep up` with a name already used by a different profile fails with
  `environment 'NAME' already exists with profile 'OTHER'`; use `--name` or `kuberep down` it first.
- KubeREP clusters are named `kuberep-<env>`. `kind get clusters` and
  `docker ps --filter name=kuberep-` show leftovers; KubeREP only ever deletes clusters through an
  environment record.

## Leftover objects from a previous run

`kuberep run --scenario ...` refuses to start when pods or Jobs of an earlier run are still in the
workload namespace `kuberep-workloads`:

```
error: objects of earlier run(s) ['<run id>', ...] are still in namespace kuberep-workloads
  hint: run `kuberep reset` (or pass --reset / reset_before_run=True) so they cannot contaminate this experiment
```

This happens when a run's cleanup did not finish (the result then lists
`cleanup left N pod(s) after Xs; run kuberep reset before the next run` under Limitations) or after
objects were created by hand. Fix with either:

```bash
kuberep reset                                   # delete the workload namespace, stack queues, owned PriorityClasses
kuberep run --scenario batch-burst --seed 7 --reset
```

Experiment files reset by default (`execution.reset_before_run: true`). `reset` keeps the cluster and
installed components.

If another run holds the environment you get
`another experiment is running in environment 'NAME'` (`hint: wait for it to finish (or use a separate environment)`).

## A run ends `incomplete`, `timeout` or `failed`

The command prints the summary and exits 1. Everything is in the result directory
(`./results/<run-id>/`, or `--results DIR`):

| file | use |
|---|---|
| `report.md` | status, error, deterministic inputs, metrics table with provenance, semantic notes, limitations |
| `summary.json` / `metrics.json` | the same, machine-readable |
| `jobs.csv` | batch: one row per job with `status` (`not-submitted`, `completed`, `failed`, `running`, `partial`, `pending`), timestamps, `queue_wait_s`, nodes |
| `pods.jsonl` | batch: per-pod observations, including `unschedulable_reason` and `disruption_reason` |
| `samples.jsonl` | batch: 1 s snapshots behind the GPU metrics |
| `events.jsonl` | Kubernetes events from the workload namespace (filtered to the run's objects when the runner reports them) |
| `rendered-objects.yaml` | exactly what was submitted |
| `effective-config.yaml` | resolved profile, topology, scenario parameters, collectors |
| `commands.jsonl` | every external command run during the experiment |
| `diagnostics/` | only when the status is not `succeeded`: `nodes.txt`, `pods.txt` (all namespaces), `events.txt`, `version.json`, and `logs-kuberep-workloads-<pod>-<container>.log` (up to 20 pods, last 300 lines) |

What each status means (definitions in [architecture/metrics.md](architecture/metrics.md#job-statuses-and-outcome-statuses)):

- **`incomplete`** (batch): no progress for `stall_s` seconds while jobs were still not done. The
  error reads `no progress for <stall_s>s with <n> job(s) not completed (see jobs.csv / unschedulable_reasons)`.
  Look at `unschedulable_reasons` in `report.md` and `jobs_pending_at_end` /
  `partial_placements_at_end`: usually the demand does not fit the topology (insufficient cpu,
  memory or GPUs, taints, node selectors) or a gang never fits. If unschedulable demand is the point
  of the scenario it sets `stall_ok: true`. Otherwise grow the topology
  (`kuberep up PROFILE -t POOL.count=N`), shrink the workload (`-p jobs=N`) or raise `-p stall_s=N`.
- **`timeout`**: the scenario timeout (or `--timeout`) elapsed. The batch error reads
  `scenario timed out after <t>s: <n> job(s) not completed` (or `timeout during submission`), the
  reconciliation error `scenario timeout (<t>s) reached before step '<step>'`. Check
  `submission_lag_s` (the host could not keep the arrival schedule), `jobs_not_submitted`, and pods
  stuck in `pods.txt`. Raise `--timeout`, use `--smoke`, or reduce the workload.
- **`failed`**: a job failed, a job could not be submitted (`<n> job(s) could not be submitted`, the
  API errors are in the semantic notes), the load generator completed zero requests, a
  reconciliation step failed, or the runner raised. Network and resilience timeouts end here too,
  e.g. `timed out after <t>s waiting for <n> call-graph service(s) ready`,
  `load generator job <name> did not finish in time` or `load generator never started`. The error line and `diagnostics/` usually point to the
  cause, for example image pull errors in `events.txt` or a crash in the pod logs.

Metrics are reported for every status, with censored distributions where jobs never started or
finished. Numbers from a non-successful run are partial; `kuberep compare` flags them.

## Where state lives

Everything KubeREP owns on the host is under `KUBEREP_HOME` (default `~/.kuberep`):

| path | contents |
|---|---|
| `envs/<env>/state.json` | environment record: profile, backend, cluster name, status, stack, components, deployed components |
| `envs/<env>/kubeconfig` | the environment's isolated kubeconfig (`kuberep kubeconfig` prints its path) |
| `envs/<env>/commands.jsonl` | journal of commands run by `kuberep up` and `kuberep down` |
| `envs/<env>/kind-config.yaml` | generated kind configuration (kind, hybrid) |
| `envs/<env>/kwok/` | kwokctl work directory (kwok) |
| `envs/<env>/deployments/<name>/` | rendered manifests of `kuberep deploy` |
| `envs/<env>/failed-diagnostics/` | diagnostics from a failed `up` |
| `envs/<env>/run.lock` | per-environment run lock |
| `current` | name of the environment last brought up |
| `traces/<trace>/<sha256 prefix>/` | downloaded trace files (`kuberep traces fetch`) |

Experiment results are not under `KUBEREP_HOME`: they go to `./results/` relative to the working
directory (`--results`, or `artifacts.directory` in an experiment file). Set `KUBEREP_HOME` to keep
separate sets of environments, e.g. for tests. KubeREP never reads or writes `~/.kube/config`.

## Verbose logging and the command journal

`-v` / `--verbose` is a global option and goes before the subcommand:

```bash
kuberep -v up operator-dev
kuberep -v run --scenario batch-burst --seed 7
```

It sets the log level to DEBUG (and shows the traceback of an unexpected error): each external command (kind, kwokctl, kubectl, helm, docker) is
logged as `INFO kuberep.tools: $ <command>`, plus progress messages from the Lab, runners and
components. A few polling commands are run quietly and not logged.

Every external command, quiet or not, that runs during an experiment, `up` or `down` is recorded
in a JSON-lines journal with `ts`, `cmd`, `rc` and `seconds` (the user's home directory is replaced
by `~`):

- during an experiment: `results/<run-id>/commands.jsonl`;
- during `up` and `down`: `~/.kuberep/envs/<env>/commands.jsonl`.

Other commands (`reset`, `stop`, `start`, `deploy`, `component install`, ...) are not journaled to a
file; use `-v` to see them.

```bash
tail -n 5 ~/.kuberep/envs/<env>/commands.jsonl
```

A non-zero `rc` marks the failing command. Its last stderr lines are also in the error message
(`command failed (exit <rc>): <command>`). For cluster-side state use
`kuberep diagnostics -o DIR` (nodes, pods, events, workload logs) and `kuberep logs`.

## kwok: "apiserver container ... is not healthy" with "is a directory" in its log

kwokctl bind-mounts certificates and kubeconfigs from `KUBEREP_HOME` into the control-plane
containers. On macOS the Docker VM (Docker Desktop, Colima) only sees shared directories (by
default the home directory); files elsewhere, e.g. a temp dir under `/var/folders`, appear as
empty directories in the container and the apiserver crash-loops. KubeREP watches the
container's restart count, fails within seconds and prints this hint. Fix: put `KUBEREP_HOME`
under a shared directory (the default `~/.kuberep` is fine) or share the directory with the VM.

## Not enough memory / Docker VM sizing

`kuberep up` estimates the environment's container memory (from the profile's measured
`spec.resources`, else a per-backend model) and refuses to start when it exceeds the memory
currently free in the Docker VM. Options: shrink the topology (`-t fleet.count=50`), stop or
destroy other environments, or enlarge the VM (e.g. `colima stop && colima start --cpu 8
--memory 16`). `KUBEREP_SKIP_RESOURCE_CHECK=1` starts anyway. Measured footprints are in
`docs/resource-requirements.md`; 8 GiB is enough for any single built-in environment, the
hybrid profiles with Volcano/Kueue need more than the bare backend numbers.

## kwok environment never becomes ready / "apiserver container ... is not running"

KubeREP shows the apiserver container's last log lines. Common causes: a host-port collision
(KubeREP now picks a free port itself and verifies that the kubeconfig points at its own
apiserver), images that cannot be pulled (see the TLS section) or a Kubernetes version without
published images (`--kubernetes-version` must exist on `registry.k8s.io`).

## "a cluster named 'kuberep-X' already exists but is not recorded"

The cluster belongs to another `KUBEREP_HOME` (e.g. a test run) or survived a crash before its
state was written. KubeREP never adopts it. Choose another `--name`, or if you are sure it is
stale, delete it yourself: `kind delete cluster --name kuberep-X` (kind/hybrid) or remove its
containers (`docker ps -a --filter label=com.docker.compose.project=kwok-kuberep-X`).

## "cluster ... belongs to another KubeREP environment"

The env-uid ConfigMap `kube-system/kuberep-env` does not match `state.json`: the cluster was
re-created from somewhere else under the same name. KubeREP refuses to stop/destroy it.

## `kuberep start` prints connection warnings / waits

Right after `docker start` the apiserver refuses TLS connections for a few seconds. KubeREP
treats this as transient and waits (up to 5 minutes) for all nodes to be Ready.

## Stopped kind clusters with several nodes

Validated: a 3-node kind cluster and a hybrid cluster with 100 virtual nodes were all Ready
again after `kuberep stop` / `kuberep start` (start 4-6 s). Node IPs are not guaranteed to be
kept across a Docker daemon restart; if nodes stay NotReady after `kuberep start`, recreate the
environment (`kuberep down` + `kuberep up`). kwok clusters are not affected.

## `kuberep verify`

`kuberep verify [-e ENV] [--quick] [--json]` checks that an environment is usable now. It does not
wait or retry. It prints one line per check and exits 1 if any check fails:

```
PASS state: ready
PASS api: v1.36.1
FAIL nodes: 4/5 Ready (not ready: kwok-fleet-3); fix: kuberep diagnostics -e tiny
PASS component:kueue: ready, functional check: ...
verify tiny: FAILED (3 passed, 1 failed, 0 skipped)
```

| check | passes when | usual fix |
|---|---|---|
| `state` | the environment is recorded as `ready` | `kuberep start -e ENV` (stopped), or recreate it |
| `api` | the API server answers (managed envs: and carries this env's identity marker) | `kuberep start -e ENV` |
| `nodes` | every node is Ready and at least the topology's node count exists | `kuberep diagnostics -e ENV` |
| `component:NAME` | CRDs exist, deployments are available, webhook services have endpoints, then the functional check passes once (`--quick` skips it) | `kuberep diagnostics -e ENV` |

If the API is unreachable, the later checks are reported as `SKIP`. `--json` returns
`{env, ok, passed, failed, skipped, checks: [{name, ok, detail, fix, skipped}]}`, and the SDK
returns the same from `Lab.verify()`.
