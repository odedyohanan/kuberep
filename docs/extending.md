# Extending KubeREP

KubeREP is extended in two ways. Catalog entries (profiles, topologies, components, scenarios,
traces) are YAML and need no code. Python plugins add scheduling stacks, scenario runners,
collectors and component functional checks. Every registry is a plain dict filled by a decorator or
`register` call, so a plugin only has to be imported before KubeREP looks the name up.

| extension point | mechanism | registry |
|---|---|---|
| Profile, Topology, Component, Scenario, Trace | YAML in the project's `.kuberep/` folder or a directory on `KUBEREP_CATALOG_PATH` | `kuberep.catalog.Catalog` |
| scheduling stack | subclass `SchedulingStack`, `register()`; entry point `kuberep.stacks` or `KUBEREP_PLUGINS` | `kuberep.scheduling.STACKS` |
| scenario runner | subclass `ScenarioRunner`, `@register_runner` | `kuberep.scenarios.RUNNERS` |
| collector | subclass `Collector`, `@register_collector` | `kuberep.observe.collectors.COLLECTORS` |
| component functional check | `@functional_check("name")` | `kuberep.components.CHECKS` |
| CLI command group | module `kuberep/cli_<feature>.py` with `register(app)` (in-tree only) | Typer app in `kuberep/cli.py` |
| trace format | `TraceAdapter`, `@register_adapter`, entry point `kuberep.trace_adapters` | see [traces.md](traces.md) |

## User catalog directories

`Catalog.load()` reads, in order:

1. the built-in catalog (`src/kuberep/catalog/`);
2. every directory in `KUBEREP_CATALOG_PATH` (separated by `os.pathsep`, i.e. `:` on macOS/Linux);
3. the project folder `.kuberep/` (see below);
4. directories passed as `Catalog.load(extra_dirs=[...])`.

Each directory uses the same layout as the built-in catalog:

```
my-catalog/
  profiles/*.yaml      kind: Profile
  topologies/*.yaml    kind: Topology
  components/*.yaml    kind: Component
  scenarios/*.yaml     kind: Scenario
  traces/*.yaml        kind: Trace   (bundled files are resolved relative to the YAML file)
```

Rules:

- A file may hold several documents separated by `---`. Every document must have
  `apiVersion: kuberep.dev/v1alpha1` and the `kind` that matches its subdirectory, otherwise loading
  fails (`expected kind 'Profile', found ...`).
- Models are strict: unknown fields are rejected. `kuberep schema Profile` (also `Topology`,
  `Component`, `Scenario`, `Trace`, `Experiment`) prints the JSON Schema.
- Later directories win: an entry with the same `metadata.name` as a built-in one replaces it.
- `kuberep catalog list` marks entries that do not come from the built-in catalog with their origin
  (`path`, `project`, `extra`); `--json` always includes an `origin` field.
- `kuberep catalog validate` checks cross references (unknown components, scenarios and stacks,
  capability mismatches, `kind` backends with virtual pools and vice versa, traces).

### Project folder

A project keeps its own catalog entries in a `.kuberep/` folder, committed with the project, so every
session (and every agent working in it) gets the same environments without setting a variable.
KubeREP looks for it from the working directory upwards:

- the nearest `.kuberep/` wins;
- the search stops at the repository root (the first directory holding `.git`);
- the home directory and anything above it are never searched, and KubeREP's state directory
  (`KUBEREP_HOME`, default `~/.kuberep`) is never taken for a project folder;
- `KUBEREP_PROJECT_DIR=<dir>` names the folder explicitly; `KUBEREP_PROJECT_DIR=none` turns
  discovery off; `Catalog.load(project=False)` skips it in code.

Discovery only reads YAML. It never imports Python code from the project.

### Project plugins

Python extensions (a collector, a scenario runner, a functional check, a stack) can live next to the
YAML, in the catalog directory's `plugins/` folder. A profile lists the files it needs:

```yaml
spec:
  extends: scheduler-large-scale
  plugins: [my_collector.py]          # .kuberep/plugins/my_collector.py
  add_collectors: [my-collector]      # registered by that file
```

- Files are imported only when the profile is used: `Lab(...)`/`kuberep up`, re-attaching to an
  environment created from it, and `kuberep catalog validate`. Listing or showing the catalog never
  imports them.
- Names are plain file names (`name.py`) in that directory's `plugins/` folder: no subfolders, no
  `..`, no absolute paths. A missing file is a load error.
- A child profile adds its plugins to its parent's.
- The environment's state records the files, so lifecycle commands on an existing environment
  re-import them. If a file has gone, they warn and carry on.
- Each file is imported once per process. It registers what it provides with the usual decorators
  (table above).

### Profiles that extend another

A profile can start from another one and change only what it needs. This is the usual shape of a
project recipe:

```yaml
# .kuberep/profiles/my-fleet.yaml
apiVersion: kuberep.dev/v1alpha1
kind: Profile
metadata:
  name: my-fleet
  description: The large virtual fleet, 200 nodes, with a node inventory.
spec:
  extends: scheduler-large-scale
  topology:
    parameters: {fleet.count: 200}
  add_collectors: [node-inventory]
```

The parent may come from any catalog directory (built-in, `KUBEREP_CATALOG_PATH`, project), and
chains are allowed. Merge rules:

| child field | effect |
|---|---|
| mapping (`resources`, `metadata`, `control_plane_args`) | merged recursively into the parent's |
| scalar or list (`backend`, `kubernetes_version`, `components`, `collectors`, ...) | replaces the parent's |
| `topology` with only `parameters` | parameters merged into the parent's |
| `topology` with `profile` or `inline` | replaces the parent's topology |
| `add_components`, `add_optional_components`, `add_collectors`, `add_scenarios`, `add_supported_stacks` | appended to the parent's list, duplicates dropped |
| `status` | the child's own; `experimental` when omitted |
| `topology` changed, `resources` not set | the parent's measured totals (`memory`, `cpus`, `startup_seconds`) are dropped; per-node keys are kept |
| `plugins` | added to the parent's |
| `platforms_validated`, `validation_evidence` | never inherited: a changed profile is not validated by its parent's evidence |

### Control-plane flags

`spec.control_plane_args` adds flags to the control plane KubeREP creates, at creation time. Keys are
`kube-apiserver`, `kube-controller-manager` and `kube-scheduler`; values map a flag name without
dashes to its value:

```yaml
spec:
  extends: scheduler-large-scale
  control_plane_args:
    kube-scheduler: {kube-api-qps: 5000, kube-api-burst: 10000}  # binding is not throttled in bursts
```

KWOK passes them with `kwokctl --extra-args`; kind and hybrid patch kind's kubeadm config.
Flags KubeREP sets itself (`kubeconfig`, `bind-address`, certificate files, ...) are refused. The
`existing` backend ignores the field with a warning. An environment that already exists keeps the
flags it was created with: recreate it (`kuberep down`, then `up`) after changing them.

Unknown fields, unknown parents, cycles and a profile extending itself are errors. To change a
built-in profile, give the child a new name. `kuberep catalog show <name>` prints the resolved
profile; `spec.extends` records the parent.

A minimal custom catalog with a topology, a profile and a batch scenario:

```yaml
# my-catalog/topologies/my-fleet.yaml
apiVersion: kuberep.dev/v1alpha1
kind: Topology
metadata:
  name: my-fleet
  description: 20 virtual CPU nodes and 4 virtual 8-GPU nodes.
spec:
  pools:
    - {name: cpu, kind: virtual, count: 20, cpu: "16", memory: 64Gi}
    - {name: gpu, kind: virtual, count: 4, cpu: "32", memory: 256Gi, gpus: 8, gpu_model: a100}
```

```yaml
# my-catalog/profiles/my-scheduling.yaml
apiVersion: kuberep.dev/v1alpha1
kind: Profile
metadata:
  name: my-scheduling
  description: My virtual fleet behind a real kind control plane.
spec:
  backend: hybrid                 # kind | kwok | hybrid | existing
  topology:
    profile: my-fleet             # catalog topology; or `inline: {pools: [...]}`
  scheduling_stack: default
  supported_stacks: [default]
  scenarios: [my-burst]
  collectors: [kubernetes-events, node-inventory]
```

```yaml
# my-catalog/scenarios/my-burst.yaml
apiVersion: kuberep.dev/v1alpha1
kind: Scenario
metadata:
  name: my-burst
  description: Two bursts of jobs.
spec:
  type: batch                     # selects the runner by its TYPE: batch | network | resilience | reconciliation | <plugin>
  requires_capabilities: [control-plane]
  parameters:
    jobs: {type: int, default: 100, minimum: 1, maximum: 1000}
    arrival_pattern: {type: str, default: burst, choices: [fixed, poisson, burst, all-at-once]}
    bursts: {type: int, default: 2, minimum: 1}
    burst_gap_s: {type: float, default: 20.0, minimum: 0}
  timeout: 900
  smoke: {jobs: 10}               # parameter overrides applied by --smoke
```

```bash
export KUBEREP_CATALOG_PATH=~/my-catalog
kuberep catalog validate
kuberep catalog show my-scheduling
kuberep up my-scheduling
kuberep run --scenario my-burst --seed 1 -p jobs=50
```

Parameters given with `-p` must be declared in `spec.parameters`; values are type-checked and
bounded by `minimum`, `maximum` and `choices`. The batch runner reads the parameters it knows
(`jobs`, `arrival_pattern`, `interval_s`, `bursts`, `burst_gap_s`, `classes`, `gang`, `target`,
`time_scale`, `complete_on`, `stall_s`, `stall_ok`); see the built-in
`src/kuberep/catalog/scenarios/batch.yaml` for complete examples.

A Component installs an upstream project with Helm (`install.type: helm`, needs `chart` and
`version`) or manifests (`install.type: manifest`, `urls`). Readiness waits for `deployments`,
`crds` and webhook `services`; `functional_check` names a registered check (see below).
`src/kuberep/catalog/components/chaos-mesh.yaml` is a full example. Trace entries are described in
[traces.md](traces.md#adding-a-trace-or-a-format).

## Loading Python plugins

Plugins register themselves when their module is imported. There are three ways to get a module
imported:

| method | when it is imported |
|---|---|
| entry point in group `kuberep.stacks` (value: a `SchedulingStack` subclass) | `kuberep.scheduling.load_plugins()` |
| `KUBEREP_PLUGINS=pkg.mod1,pkg.mod2` (comma separated module names, must be importable) | `kuberep.scheduling.load_plugins()` |
| `import my_plugin` in your own code (Python SDK, pytest) | when you import it |

`load_plugins()` runs once per process. The CLI calls it at startup for every command, and
`kuberep catalog validate` and `get_stack()` call it too, so a plugin module can register stacks,
scenario runners, collectors and functional checks in one place. With the Python SDK, either set
`KUBEREP_PLUGINS` before creating a `Lab` or import your module yourself.

## Adding a scheduling stack

A stack is a composition of layers (admission, queue manager, pod scheduler, job controller; see
[ADR 0003](adr/0003-scheduling-stack-composition.md)). The contract is
`kuberep.scheduling.base.SchedulingStack`:

| member | required | meaning |
|---|---|---|
| `NAME`, `DESCRIPTION` | yes | registry key and one-line description |
| `COMPONENTS` | no | catalog Component names installed (in `depends_on` order) and functionally verified when the stack is selected |
| `LAYERS` | no | `{"admission", "queue_manager", "pod_scheduler", "job_controller"}` -> name or `None`. A truthy `admission` makes the batch runner report `admission_wait_s` from `job_times()` |
| `SEMANTICS` | no | documented behaviour, printed under every batch result and in comparisons |
| `render(job, ctx) -> Rendered` | yes | canonical `Job` -> list of Kubernetes objects plus `semantic_notes` for every field that cannot be honoured |
| `setup(kube, ctx, topology)` / `teardown(kube, ctx)` | no | create / delete stack-level objects (queues, flavors). `teardown` is also called by `kuberep reset` with `run_id="*"` |
| `job_times(kube, ctx) -> dict[job_id, JobTimes]` | no | per-job admission time for stacks with an admission layer |

Helpers: `object_name(job, ctx)` (job id plus run suffix, so runs never collide),
`labels(job, ctx)` (ownership, run, job and class labels) and
`pod_template(job, ctx, scheduler_name=...)`. Use `pod_template`: it sets the requests and limits,
the KWOK toleration, node selector and stage-delay annotations for virtual targets, and the labels
the pod observer selects on (`kuberep.dev/run=<run id>`). Pods without the run label are not
observed, so the run would measure nothing.

Built-in stacks live in `src/kuberep/scheduling/` and are discovered automatically: every module
named `stack_*.py` in that package is imported at startup and registers itself. Stacks outside the
repository use an entry point or `KUBEREP_PLUGINS`.

Example: a secondary scheduler deployed as a catalog component, with a functional check, in a
package `my_kuberep_ext`:

```python
# my_kuberep_ext/stack.py
from kuberep.components import functional_check
from kuberep.config import Component
from kuberep.errors import ComponentError
from kuberep.kube import Kube
from kuberep.scheduling import register
from kuberep.scheduling.base import RenderContext, Rendered, SchedulingStack
from kuberep.workloads.model import Job


@register
class MySchedulerStack(SchedulingStack):
    NAME = "my-scheduler"
    DESCRIPTION = "Secondary scheduler 'my-scheduler' + batch/v1 Job controller"
    COMPONENTS = ["my-scheduler"]
    LAYERS = {"admission": None, "queue_manager": None,
              "pod_scheduler": "my-scheduler", "job_controller": "batch/v1 Job controller"}
    SEMANTICS = ["No gang scheduling: min_available is ignored (reported per job)."]
    SCHEDULER_NAME = "my-scheduler"

    def render(self, job: Job, ctx: RenderContext) -> Rendered:
        notes = []
        if job.min_available and job.min_available > 1:
            notes.append(f"{job.id}: min_available={job.min_available} ignored (no gang scheduling)")
        if job.queue:
            notes.append(f"{job.id}: queue '{job.queue}' ignored (no queue manager)")
        obj = {
            "apiVersion": "batch/v1",
            "kind": "Job",
            "metadata": {"name": self.object_name(job, ctx), "namespace": ctx.namespace,
                         "labels": self.labels(job, ctx)},
            "spec": {
                "parallelism": job.replicas,
                "completions": job.replicas,
                "backoffLimit": 0,
                "template": self.pod_template(job, ctx, scheduler_name=self.SCHEDULER_NAME),
            },
        }
        return Rendered([obj], notes)


@functional_check("my-scheduler-running")
def my_scheduler_running(kube: Kube, comp: Component) -> str:
    for name in comp.spec.readiness.deployments:
        if not kube.deployment_ready(comp.spec.namespace or "default", name):
            raise ComponentError(f"deployment {name} not ready")
    return f"{len(comp.spec.readiness.deployments)} deployment(s) ready"
```

Register it with an entry point in the plugin package's `pyproject.toml`:

```toml
[project.entry-points."kuberep.stacks"]
my-scheduler = "my_kuberep_ext.stack:MySchedulerStack"
```

or without packaging: `KUBEREP_PLUGINS=my_kuberep_ext.stack` (the module must be on `PYTHONPATH`).

The stack needs a catalog component named `my-scheduler` (in a `KUBEREP_CATALOG_PATH` directory,
with `functional_check: my-scheduler-running`). A profile only accepts the stack if its
`supported_stacks` is empty or lists it, so add it there (copy or override the profile in your
catalog):

```yaml
  scheduling_stack: default
  supported_stacks: [default, my-scheduler]
```

```bash
kuberep stack list                                  # shows layers and semantics
kuberep stack select my-scheduler                   # installs + verifies its components
kuberep compare --stacks default,my-scheduler --scenario my-burst --seed 1
```

The batch runner deletes `jobs.batch`, `deployments`, `services`, `pods` and `configmaps` carrying the
run label. If `render` produces other kinds (for example a custom job CRD), delete them in
`teardown`.

## Adding a scenario runner

A Scenario's `spec.type` selects a runner class from `RUNNERS`. The contract is
`kuberep.scenarios.base`:

- `ScenarioRunner.TYPE` is the registry key; `run(ctx: RunContext) -> ScenarioOutcome` is required.
- `RunContext` carries `kube`, `scenario`, `params` (resolved and validated), `seed`, `run_id`,
  `namespace` (`kuberep-workloads`), `timeout`, `capabilities`, `topology`, `artifacts`
  (an `ArtifactWriter` with `json`, `jsonl`, `yaml`, `csv`, `text`), `stack`, `env_dir`, `backend`
  and the workload source fields.
- `ScenarioOutcome` has `status` (`succeeded`, `failed`, `timeout`; the batch runner also uses
  `incomplete`), `metrics` (`Metric` objects with provenance, see
  [architecture/metrics.md](architecture/metrics.md)), `semantic_notes`, `limitations`, `inputs`,
  `error` and `details`. Put the names of the objects you created in `details["run_objects"]` to
  restrict the `kubernetes-events` collector to them.
- `cleanup(ctx)` deletes objects labelled `kuberep.dev/run=<run id>` of the kinds in
  `CLEANUP_KINDS` and waits up to 120 s for their pods. The Lab calls it after success, failure and
  interrupt. Override it (and call `super().cleanup(ctx)`) for extra resources.

The Lab handles the rest: capability and component checks, parameter validation, the environment
lock, artifacts, diagnostics on failure and the result. `ExperimentTimeout` (or
`TimeoutError`) ends the run as `timeout`; any other `KubeREPError` as `failed` with its message;
any other exception as `failed` with its type name.

Every module in `src/kuberep/scenarios/` except `base` is imported when the package is imported, so
in-tree runners register themselves by being placed there.

`spec.type` is any lowercase name; `kuberep catalog validate` reports scenarios whose type has no
registered runner. Registering a `TYPE` that already exists replaces the built-in runner.

```python
# my_kuberep_ext/runner.py
from kuberep.observe.clock import now
from kuberep.observe.metrics import Metric, distribution
from kuberep.safety import OWNED_LABELS, RUN_LABEL
from kuberep.scenarios import RunContext, ScenarioOutcome, ScenarioRunner, register_runner


@register_runner
class ChurnRunner(ScenarioRunner):
    TYPE = "churn"
    CLEANUP_KINDS = ("configmaps",)

    def run(self, ctx: RunContext) -> ScenarioOutcome:
        n = int(ctx.params.get("objects", 10))
        latencies = []
        for i in range(n):
            body = {"apiVersion": "v1", "kind": "ConfigMap",
                    "metadata": {"name": f"churn-{i}", "namespace": ctx.namespace,
                                 "labels": {**OWNED_LABELS, RUN_LABEL: ctx.run_id}}}
            t0 = now()
            ctx.kube.apply_objects([body])
            latencies.append(now() - t0)
        ctx.artifacts.json("churn.json", {"latencies_s": latencies})
        return ScenarioOutcome(
            status="succeeded",
            metrics=[Metric(name="apply_latency_s", value=distribution(latencies), unit="s",
                            provenance="measured", source="client clock around kubectl apply",
                            samples=len(latencies))],
            details={"run_objects": [f"churn-{i}" for i in range(n)]},
        )
```

```yaml
# my-catalog/scenarios/configmap-churn.yaml
apiVersion: kuberep.dev/v1alpha1
kind: Scenario
metadata:
  name: configmap-churn
  description: Create N ConfigMaps and time each apply.
spec:
  type: churn
  requires_capabilities: [control-plane]
  parameters:
    objects: {type: int, default: 10, minimum: 1, maximum: 500}
  timeout: 300
```

## Adding a collector

Collectors wrap a run: `start(ctx)` is called before the runner, `stop(ctx, run_objects)` after it
(also on failure) and before the runner's cleanup, so the run's pods still exist in `stop`. `stop` returns metrics and may write files with `ctx.artifacts`. A collector
metric whose name the runner already emitted is dropped, and a collector exception becomes a
`limitations` entry (`collector <NAME> failed: ...`) instead of failing the run.

Built-in collectors (`kuberep/observe/collectors.py`):

| name | output |
|---|---|
| `kubernetes-events` | `events.jsonl`, metric `kubernetes_events` (filtered to the run's objects when the runner reports them) |
| `node-inventory` | `nodes.json`, metric `nodes_total`. Always added to the collector list |
| `scheduling-metrics` | no-op marker; batch runs always compute scheduling metrics |

Collectors are selected by name in the profile (`spec.collectors`, default `[kubernetes-events]`) or
in an experiment (`observability.collectors`, which replaces the profile list). Unknown names are
rejected by `kuberep validate` and before a run starts.

```python
# my_kuberep_ext/collector.py
from kuberep.observe.collectors import Collector, register_collector
from kuberep.observe.metrics import Metric


@register_collector
class NamespaceCountCollector(Collector):
    NAME = "namespace-count"
    DESCRIPTION = "number of namespaces at the end of the run (namespaces.json)"

    def stop(self, ctx, run_objects=None):
        names = [ns.metadata.name for ns in ctx.kube.core.list_namespace().items]
        ctx.artifacts.json("namespaces.json", names)
        return [Metric(name="namespaces_total", value=len(names), unit="namespaces",
                       provenance="measured", source="core/v1 namespaces")]
```

With the CLI, list the module in `KUBEREP_PLUGINS`. With the SDK, import it and pass
`lab.run(..., collectors=["kubernetes-events", "namespace-count"])`.

A built-in collector goes in `src/kuberep/observe/collectors.py`, or in its own module under
`observe/` that is imported at the bottom of `collectors.py` (as `recorder` is), so it registers
whenever collectors are loaded. Add a row to the table above and a unit test with a fake `ctx.kube`
(see `tests/unit/test_recorder.py`).

## Adding a component functional check

A functional check proves a component works by using it through the API. It is a function
`(kube: Kube, comp: Component) -> str` registered with `@functional_check("name")` from
`kuberep.components`. It returns a short evidence string (stored in the install report as
`functional`) or raises `ComponentError`. `verify()` retries it up to 10 times on `ComponentError` or
`ApiException`, sleeping 2, 4, ... up to 10 s between attempts, because webhooks often need a few
seconds after readiness.

The component names the check in `spec.functional_check`. An unknown name fails the install with
`component <name>: unknown functional check '<check>'`. Built-in: `crds-established` (every CRD in
`spec.readiness.crds` has condition `Established=True`), in `kuberep/components/checks.py`.
Stack-specific checks belong next to their stack and register when that module is imported
(`kuberep/scheduling/checks.py` is imported for that purpose). The `my-scheduler-running` check in
the stack example above is a complete out-of-tree example.

```bash
kuberep component install my-scheduler    # install, wait for readiness, run the check
```

## Adding CLI commands

`kuberep/cli.py` imports every module of the `kuberep` package whose name starts with `cli_` and
calls its `register(app)` with the root Typer app. `cli_dev.py` (`deploy`, `undeploy`, `test`) and
`cli_traces.py` (`traces ...`) are examples. Discovery scans only the `kuberep` package, so this is an
extension point for in-tree features, not for external packages. A module that fails to import or
register prints `warning: CLI extension <module> failed to load: <error>` and the other commands keep
working.

```python
# src/kuberep/cli_nodes.py
import typer


def register(app: typer.Typer) -> None:
    from .cli import EnvOpt, JsonOpt, _lab, _out

    @app.command("nodes")
    def nodes_cmd(env: EnvOpt = None, as_json: JsonOpt = False) -> None:
        """List the environment's nodes with their KubeREP pool."""
        lab = _lab(env)
        _out([{"name": n.metadata.name, "pool": (n.metadata.labels or {}).get("kuberep.dev/pool")}
              for n in lab.kube.nodes()], as_json)
```

Import `cli` helpers inside `register` (not at module level) to avoid a circular import. Raise
`KubeREPError` subclasses for user-facing errors: `main()` prints them with their hint and exits
with the error's exit code (2 configuration, 3 prerequisite, 4 safety, 1 otherwise).

## External components

A component can run next to the cluster instead of inside it: `install: {type: external, handler: NAME}`.
The handler (registered with `@register_handler("NAME")` in `kuberep.components.external`) creates
and removes a Docker Compose project named `kuberep-<env>-<component>`. KubeREP calls it on
`component install`/`remove`, `stop`, `start` and `down`, and from `verify`. Endpoints it returns are
recorded in the environment state and shown by `kuberep status`.

The built-in `observability` component runs Prometheus and Grafana this way. It joins the cluster's
Docker network, scrapes the API server (on KWOK also the scheduler, controller-manager and
kwok-controller) with the environment's own credentials, and publishes both UIs on random loopback
ports. Its data volumes are removed with the environment.
