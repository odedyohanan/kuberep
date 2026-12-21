"""``kuberep`` command line interface (Typer).

Exit codes: 0 ok, 1 runtime/experiment failure, 2 invalid configuration, 3 missing prerequisite,
4 safety refusal, 130 interrupted.
"""

from __future__ import annotations

import json
import logging
import sys
from pathlib import Path
from typing import Annotated, Any

import typer
import yaml

from .errors import KubeREPError

app = typer.Typer(help="KubeREP - Kubernetes Reproducible Experimentation Platform", no_args_is_help=True,
                  pretty_exceptions_enable=False, add_completion=False)
catalog_app = typer.Typer(help="Inspect and validate the environment catalog", no_args_is_help=True)
stack_app = typer.Typer(help="Scheduling stacks", no_args_is_help=True)
component_app = typer.Typer(help="Infrastructure components", no_args_is_help=True)
app.add_typer(catalog_app, name="catalog")
app.add_typer(stack_app, name="stack")
app.add_typer(component_app, name="component")

EnvOpt = Annotated[str | None, typer.Option("--env", "-e", help="environment name (default: the only/current one)")]
JsonOpt = Annotated[bool, typer.Option("--json", help="machine-readable JSON output")]


def _out(data: Any, as_json: bool) -> None:
    if as_json:
        typer.echo(json.dumps(data, indent=2, default=str))
    elif isinstance(data, str):
        typer.echo(data)
    else:
        typer.echo(yaml.safe_dump(data, sort_keys=False, default_flow_style=False).rstrip())


def _params(items: list[str] | None) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for it in items or []:
        if "=" not in it:
            raise typer.BadParameter(f"expected KEY=VALUE, got '{it}'")
        k, v = it.split("=", 1)
        out[k] = yaml.safe_load(v)
    return out


def _lab(env: str | None):
    from .lab import Lab
    from .state import resolve_env

    st = resolve_env(env)
    return Lab.attach(st.name)


@app.callback()
def _main(verbose: Annotated[bool, typer.Option("--verbose", "-v", help="log every command")] = False) -> None:
    logging.basicConfig(level=logging.DEBUG if verbose else logging.WARNING,
                        format="%(levelname)s %(name)s: %(message)s")
    for noisy in ("urllib3", "kubernetes"):  # connection retries while a cluster (re)starts are expected noise
        logging.getLogger(noisy).setLevel(logging.WARNING if verbose else logging.ERROR)
    from .scheduling import load_plugins

    load_plugins()  # plugins may register stacks, runners and collectors used by any command


# ------------------------------------------------------------------ doctor


@app.command()
def doctor(as_json: JsonOpt = False) -> None:
    """Check host prerequisites (container runtime, kind, kwokctl, kubectl, helm, resources)."""
    from .doctor import run_doctor

    report = run_doctor()
    _out(report, as_json)
    if not report["ok"]:
        raise typer.Exit(3)


# ------------------------------------------------------------------ catalog


@catalog_app.command("list")
def catalog_list(kind: Annotated[str, typer.Argument(
                     help="profiles|scenarios|topologies|components|traces|stacks")] = "profiles",
                 as_json: JsonOpt = False) -> None:
    """List catalog entries with their validation status."""
    from .catalog import Catalog
    from .scheduling import STACKS, load_plugins

    cat = Catalog.load()
    if kind == "stacks":
        load_plugins()
        rows: list[dict[str, Any]] = [{"name": n, "description": s.DESCRIPTION, "components": s.COMPONENTS}
                                      for n, s in sorted(STACKS.items())]
    else:
        tables: dict[str, dict[str, Any]] = {
            "profiles": cat.profiles, "scenarios": cat.scenarios, "topologies": cat.topologies,
            "components": cat.components, "traces": cat.traces}
        table = tables.get(kind)
        if table is None:
            raise typer.BadParameter("kind: profiles|scenarios|topologies|components|traces|stacks")
        rows = [{"name": n, "status": getattr(o, "status", None) and o.status.value,
                 "origin": cat.origins.get(f"{o.kind}/{n}", "builtin"),
                 "description": o.metadata.description} for n, o in sorted(table.items())]
    if as_json:
        _out(rows, True)
        return
    show_origin = any(r.get("origin", "builtin") != "builtin" for r in rows)
    for r in rows:
        status = f"[{r['status']}]" if r.get("status") else ""
        origin = f"{r['origin']:<10} " if show_origin else ""
        typer.echo(f"{r['name']:<26} {status:<22} {origin}{r.get('description', '')}")


@catalog_app.command("show")
def catalog_show(name: str, kind: Annotated[str, typer.Option(help="profile|scenario|topology|component")] = "profile",
                 as_json: JsonOpt = False) -> None:
    """Show a catalog entry (profiles include the resolved topology)."""
    from .catalog import Catalog
    from .topology import summarize

    cat = Catalog.load()
    tables: dict[str, dict[str, Any]] = {"profile": cat.profiles, "scenario": cat.scenarios,
                                         "topology": cat.topologies, "component": cat.components}
    if kind in tables and name not in tables[kind]:
        others = [k for k, t in tables.items() if name in t]
        if others:
            from .errors import CatalogError

            raise CatalogError(f"unknown {kind} '{name}'", hint=f"it is a {others[0]}: add --kind {others[0]}")
    obj: Any = {"profile": cat.profile, "scenario": cat.scenario, "topology": cat.topology,
                "component": cat.component}[kind](name)
    data = obj.model_dump(mode="json", exclude_defaults=False)
    if kind == "profile":
        data["resolved_topology"] = summarize(cat.resolve_topology(obj.spec.topology))
        data["source"] = cat.sources.get(f"Profile/{name}")
    data["origin"] = cat.origins.get(f"{obj.kind}/{name}", "builtin")
    _out(data, as_json)


@catalog_app.command("validate")
def catalog_validate(as_json: JsonOpt = False) -> None:
    """Validate every catalog entry and cross-reference (components, scenarios, stacks, capabilities)."""
    from .catalog import Catalog
    from .scheduling import load_plugins

    load_plugins()
    problems = Catalog.load().validate_all()
    _out({"ok": not problems, "problems": problems}, as_json)
    if problems:
        raise typer.Exit(2)


SCHEMA_KINDS = "Profile|Topology|Component|Scenario|Trace|Experiment|DevComponent|ReconciliationTest"


@app.command()
def schema(kind: Annotated[str, typer.Argument(help=SCHEMA_KINDS)]) -> None:
    """Print the JSON Schema of a configuration kind."""
    from .config import KINDS

    if kind not in KINDS:
        raise typer.BadParameter(f"one of {', '.join(KINDS)}")
    typer.echo(json.dumps(KINDS[kind].model_json_schema(), indent=2))


@app.command()
def validate(path: Path, as_json: JsonOpt = False) -> None:
    """Validate an experiment YAML (schema, catalog references, capabilities) without provisioning."""
    from .catalog import Catalog, load_experiment
    from .lab import Lab

    exp = load_experiment(path)
    cat = Catalog.load()
    lab = Lab.from_experiment(exp, catalog=cat)
    sc = cat.scenario(exp.workload.scenario)
    params = sc.resolve_parameters(exp.workload.parameters, smoke=exp.execution.smoke)
    missing = set(sc.spec.requires_capabilities) - lab.capabilities
    if missing:
        from .errors import CapabilityError

        raise CapabilityError(f"scenario '{sc.metadata.name}' requires {sorted(m.value for m in missing)} "
                              f"not provided by backend '{lab.backend_name}'")
    if exp.workload.source == "trace" or params.get("trace"):
        lab._resolve_trace(sc, dict(params), exp.workload.source, exp.workload.trace)
    if exp.scheduling.stack:
        from .scheduling import get_stack

        get_stack(exp.scheduling.stack)
        supported = lab.profile.spec.supported_stacks
        if supported and exp.scheduling.stack not in supported:
            _fail(f"stack '{exp.scheduling.stack}' not supported by profile '{exp.environment.profile}'")
    from .execution import resolve_collectors

    resolve_collectors(lab, exp.observability.collectors)
    if sc.spec.type == "batch" and exp.workload.source == "none":
        _fail("batch scenarios need a workload: source must be synthetic, trace or file")
    if exp.workload.source == "trace" and not exp.workload.trace:
        _fail("workload.source 'trace' requires workload.trace")
    if exp.workload.source == "file" and not exp.workload.file:
        _fail("workload.source 'file' requires workload.file")
    from .topology import summarize

    _out({"ok": True, "experiment": exp.metadata.name, "profile": exp.environment.profile,
          "backend": lab.backend_name, "capabilities": sorted(c.value for c in lab.capabilities),
          "effective_parameters": params, "topology": summarize(lab.topology)}, as_json)


def _fail(msg: str) -> None:
    from .errors import ConfigError

    raise ConfigError(msg)


# ------------------------------------------------------------------ lifecycle


@app.command()
def up(
    profile: str,
    name: Annotated[str | None, typer.Option("--name", help="environment name (default: profile name)")] = None,
    set_: Annotated[list[str] | None, typer.Option("--topology-param", "-t",
                                                   help="topology override POOL[.FIELD]=VALUE")] = None,
    kubernetes_version: Annotated[str | None, typer.Option("--kubernetes-version")] = None,
    stack: Annotated[str | None, typer.Option("--stack", help="scheduling stack to install")] = None,
    kubeconfig: Annotated[Path | None, typer.Option("--kubeconfig",
                                                    help="use an existing cluster (see --allow-existing)")] = None,
    context: Annotated[str | None, typer.Option("--context", help="context of --kubeconfig to use (required)")] = None,
    allow_existing: Annotated[bool, typer.Option("--allow-existing", help="permit a non-KubeREP cluster")] = False,
    allow_component_install: Annotated[bool, typer.Option(
        "--allow-component-install", help="existing clusters: allow KubeREP to install components")] = False,
    dry_run: Annotated[bool, typer.Option("--dry-run", help="validate and print the effective profile only")] = False,
    as_json: JsonOpt = False,
) -> None:
    """Create (or resume) a persistent environment from a catalog profile."""
    from .config import TopologyRef
    from .errors import ConfigError
    from .lab import Lab
    from .state import EnvState
    from .topology import summarize

    topo = TopologyRef(parameters=_params(set_)) if set_ else None
    env_name = name or profile
    if EnvState.exists(env_name) and EnvState.load(env_name).status != "destroyed":
        # Resume an existing environment; refuse silently different settings.
        lab = Lab.attach(env_name)
        if lab.profile.metadata.name != profile:
            raise ConfigError(f"environment '{env_name}' already exists with profile '{lab.profile.metadata.name}'",
                              hint="choose another --name or `kuberep down` it first")
        if set_ or kubernetes_version or kubeconfig:
            raise ConfigError(f"environment '{env_name}' already exists; topology/version/kubeconfig cannot change",
                              hint=f"`kuberep down -e {env_name}` first, or choose another --name")
    else:
        lab = Lab(profile, name=name, topology=topo, kubernetes_version=kubernetes_version, persistent=True,
                  kubeconfig=kubeconfig, context=context, allow_existing=allow_existing,
                  allow_component_install=allow_component_install)
    if stack:
        lab.check_stack(stack)
    if dry_run:
        from .resources import estimate

        est = estimate(lab.backend_name, lab.topology, lab.profile.spec.resources)
        _out({"profile": lab.profile.model_dump(mode="json"), "backend": lab.backend_name,
              "capabilities": sorted(c.value for c in lab.capabilities), "topology": summarize(lab.topology),
              "estimated_memory_mib": est.memory_mib if est else None},
             as_json)
        return
    lab.up()
    if stack:
        lab.use_scheduling_stack(stack)
    _out(lab.status(), as_json)


@app.command()
def status(env: EnvOpt = None, all_: Annotated[bool, typer.Option("--all", help="list all environments")] = False,
           as_json: JsonOpt = False) -> None:
    """Show environment status (or list all environments)."""
    from .state import EnvState

    if all_ or (env is None and len([e for e in EnvState.list()]) != 1):
        rows = [{"name": e.name, "profile": e.profile, "backend": e.backend, "status": e.status, "stack": e.stack}
                for e in EnvState.list()]
        if not rows and not as_json:
            typer.echo("no environments; create one with `kuberep up PROFILE`")
            return
        _out(rows, as_json)
        return
    _out(_lab(env).status(), as_json)


@app.command()
def verify(env: EnvOpt = None,
           quick: Annotated[bool, typer.Option("--quick", help="skip component functional checks")] = False,
           as_json: JsonOpt = False) -> None:
    """Check that the environment is usable now: one PASS/FAIL line per check, with a fix. Exit 1 on failure."""
    from .verify import run_checks, summary

    lab = _lab(env)
    checks = run_checks(lab, quick=quick)
    result = summary(checks)
    if as_json:
        _out({"env": lab.name, **result}, True)
    else:
        for c in checks:
            typer.echo(c.line())
        typer.echo(f"verify {lab.name}: {'ok' if result['ok'] else 'FAILED'} "
                   f"({result['passed']} passed, {result['failed']} failed, {result['skipped']} skipped)")
    if not result["ok"]:
        raise typer.Exit(1)


GUIDES = {"all": "agent_guide.md", "operator": "agent_guide_operator.md"}


@app.command("agent-guide")
def agent_guide(
    for_: Annotated[str, typer.Option("--for", help="all (default) | operator: the short guide for a repo with a "
                                                    "controller (for its CLAUDE.md / AGENTS.md)")] = "all",
) -> None:
    """Print the short usage contract for AI coding agents (also shipped as a skill / AGENTS.md block)."""
    from importlib.resources import files

    if for_ not in GUIDES:
        raise typer.BadParameter(f"one of {', '.join(GUIDES)}", param_hint="--for")
    typer.echo(files("kuberep").joinpath(GUIDES[for_]).read_text().rstrip())


def _lab_destructive(env: str | None, yes: bool, what: str):
    """Resolve the env for a destructive command; implicit selection only when unambiguous (K-ARCH-18)."""
    from .errors import ConfigError
    from .state import EnvState, resolve_env

    if env is None and not yes:
        active = [e.name for e in EnvState.list() if e.status != "destroyed"]
        if len(active) > 1:
            raise ConfigError(f"`{what}` needs an explicit environment when several exist",
                              hint=f"pass --env NAME (one of: {', '.join(active)}), or --yes for the current one")
    st = resolve_env(env)
    if env is None and not yes and st.backend == "existing":
        raise ConfigError(f"`{what}` on an existing (non-KubeREP) cluster needs --env {st.name}")
    return _lab(st.name)


@app.command()
def down(env: EnvOpt = None, yes: Annotated[bool, typer.Option("--yes", "-y")] = False) -> None:
    """Destroy an environment's cluster and forget it (an existing cluster is only forgotten)."""
    lab = _lab_destructive(env, yes, "down")
    if not yes and sys.stdin.isatty():
        typer.confirm(f"destroy environment '{lab.name}' (cluster {lab.state.cluster_name})?", abort=True)
    lab.down()
    typer.echo(f"environment '{lab.name}' destroyed")


@app.command()
def stop(env: EnvOpt = None) -> None:
    """Stop the environment's cluster containers (state is kept)."""
    _lab(env).stop()
    typer.echo("stopped")


@app.command()
def start(env: EnvOpt = None) -> None:
    """Start a stopped environment."""
    _lab(env).start()
    typer.echo("started")


@app.command()
def reset(env: EnvOpt = None, yes: Annotated[bool, typer.Option("--yes", "-y")] = False) -> None:
    """Remove experiment state but keep cluster and components.

    Deletes the KubeREP-owned workload namespace `kuberep-workloads` with EVERYTHING in it (also
    objects you created there yourself), the stack's queue objects and KubeREP-owned
    PriorityClasses. Objects in other namespaces are never touched.
    """
    _lab_destructive(env, yes, "reset").reset()
    typer.echo("reset complete")


@app.command()
def kubeconfig(env: EnvOpt = None) -> None:
    """Print the path of the environment's isolated kubeconfig (use with `kubectl --kubeconfig`)."""
    from .state import resolve_env

    typer.echo(resolve_env(env).kubeconfig)


@app.command()
def diagnostics(out: Annotated[Path, typer.Option("--out", "-o")] = Path("./kuberep-diagnostics"),
                env: EnvOpt = None) -> None:
    """Collect nodes, pods, events and logs into a directory."""
    files = _lab(env).diagnostics(out)
    typer.echo(f"wrote {len(files)} files to {out}")


@app.command()
def logs(env: EnvOpt = None, namespace: Annotated[str, typer.Option("-n")] = "kuberep-workloads",
         selector: Annotated[str | None, typer.Option("-l", help="label selector")] = None,
         tail: int = 100) -> None:
    """Show logs of pods in the workload namespace (or another namespace)."""
    lab = _lab(env)
    args = ["logs", "-n", namespace, f"--tail={tail}", "--prefix", "--all-containers"]
    args += ["-l", selector] if selector else ["-l", "kuberep.dev/owned-by=kuberep"]
    proc = lab.kube.kubectl(*args, check=False)
    typer.echo(proc.stdout or proc.stderr)


# ------------------------------------------------------------------ stacks / components


@stack_app.command("list")
def stack_list(as_json: JsonOpt = False) -> None:
    """List scheduling stacks and their layers."""
    from .scheduling import STACKS, get_stack, load_plugins

    load_plugins()
    _out([get_stack(n).describe() for n in sorted(STACKS)], as_json)


@stack_app.command("select")
def stack_select(name: str, env: EnvOpt = None,
                 strategy: Annotated[str, typer.Option(help="in-place | recreate")] = "in-place") -> None:
    """Switch the environment's scheduling stack (installs and verifies components)."""
    lab = _lab(env)
    lab.use_scheduling_stack(name, strategy=strategy)
    typer.echo(f"stack '{name}' active in '{lab.name}' (strategy: {strategy})")


@component_app.command("install")
def component_install(name: str, env: EnvOpt = None, as_json: JsonOpt = False) -> None:
    """Install a catalog component, wait for readiness and run its functional check."""
    rep = _lab(env).install_component(name)
    _out(rep.__dict__, as_json)


@component_app.command("remove")
def component_remove(name: str, env: EnvOpt = None,
                     yes: Annotated[bool, typer.Option("--yes", "-y")] = False) -> None:
    """Uninstall a component and its cluster-scoped leftovers (only components KubeREP installed)."""
    _lab_destructive(env, yes, "component remove").remove_component(name)
    typer.echo(f"removed {name}")


# ------------------------------------------------------------------ experiments


@app.command()
def run(
    experiment: Annotated[Path | None, typer.Argument(help="experiment YAML (alternative to --scenario)")] = None,
    scenario: Annotated[str | None, typer.Option("--scenario", "-s")] = None,
    seed: Annotated[int | None, typer.Option("--seed")] = None,
    param: Annotated[list[str] | None, typer.Option("--param", "-p", help="scenario parameter KEY=VALUE")] = None,
    smoke: Annotated[bool, typer.Option("--smoke", help="use the scenario's small smoke variant")] = False,
    timeout: Annotated[float | None, typer.Option("--timeout")] = None,
    trace: Annotated[str | None, typer.Option("--trace", help="replay a catalog trace as the workload")] = None,
    workload_file: Annotated[Path | None, typer.Option(
        "--workload-file", help="replay a BatchWorkload JSON file (docs/workloads.md)")] = None,
    reset_first: Annotated[bool, typer.Option("--reset", help="reset experiment state before running")] = False,
    results: Annotated[Path | None, typer.Option("--results", help="artifact base directory [default: ./results]")] = None,
    env: EnvOpt = None,
    as_json: JsonOpt = False,
) -> None:
    """Run a scenario in an environment, or a complete experiment YAML (creates the env if needed).

    With an experiment file, --seed/--timeout/--trace/--reset/--results/--env override the file's
    values; the overrides are recorded in the run's effective-config.yaml.
    """
    from .lab import Lab

    if timeout is not None and timeout <= 0:
        raise typer.BadParameter("--timeout must be positive")
    if trace and workload_file:
        raise typer.BadParameter("--trace and --workload-file are alternatives")
    source = "trace" if trace else "file" if workload_file else "synthetic"
    wfile = str(workload_file.resolve()) if workload_file else None
    if experiment is not None:
        if scenario or param or smoke:
            raise typer.BadParameter("--scenario/--param/--smoke cannot be combined with an experiment file; "
                                     "set them in the experiment YAML")
        from .catalog import load_experiment

        exp = load_experiment(experiment)
        if seed is not None:
            exp.workload.seed = seed
        if timeout is not None:
            exp.execution.timeout = int(timeout)
        if trace:
            exp.workload.source, exp.workload.trace = "trace", trace
        if wfile:
            exp.workload.source, exp.workload.file = "file", wfile
        if reset_first:
            exp.execution.reset_before_run = True
        if results is not None:
            exp.artifacts.directory = str(results)
        if env:
            exp.environment.name = env
        lab = Lab.from_experiment(exp)
        lab.up()
        try:
            result = lab.run_experiment(exp)
        finally:
            if not exp.execution.keep_environment and lab.created:  # never destroy an env we only attached
                lab.down()
    else:
        if not scenario:
            raise typer.BadParameter("give an experiment file or --scenario")
        lab = _lab(env)
        lab.results_dir = results or Path("./results")
        result = lab.run(scenario, seed=seed, parameters=_params(param), smoke=smoke, timeout=timeout,
                         workload_source=source, trace=trace, workload_file=wfile,
                         reset_before_run=reset_first)
    _out(result.summary_dict() if as_json else result.summary(), as_json)
    if not result.ok:
        raise typer.Exit(1)


@app.command()
def compare(
    stacks: Annotated[str, typer.Option("--stacks", help="comma-separated, e.g. default,volcano,kueue")],
    scenario: Annotated[str, typer.Option("--scenario", "-s")],
    profile: Annotated[str | None, typer.Option("--profile", help="create a temporary env from this profile")] = None,
    seed: Annotated[int, typer.Option("--seed")] = 42,
    param: Annotated[list[str] | None, typer.Option("--param", "-p")] = None,
    smoke: Annotated[bool, typer.Option("--smoke")] = False,
    strategy: Annotated[str, typer.Option(help="in-place | recreate")] = "in-place",
    trace: Annotated[str | None, typer.Option("--trace")] = None,
    results: Annotated[Path, typer.Option("--results")] = Path("./results"),
    keep: Annotated[bool, typer.Option("--keep", help="keep the temporary environment")] = False,
    env: EnvOpt = None,
    as_json: JsonOpt = False,
) -> None:
    """Run the same seeded scenario against several scheduling stacks and compare."""
    from .lab import Lab

    names = [s.strip() for s in stacks.split(",") if s.strip()]
    created = False
    if profile:
        from .state import EnvState

        env_name = env or profile
        if EnvState.exists(env_name) and EnvState.load(env_name).status != "destroyed":
            lab = Lab.attach(env_name, results_dir=results)
        else:
            lab = Lab(profile, name=env, persistent=True, results_dir=results)
        lab.up()
        created = lab.created  # decided by up(): True only if it provisioned the cluster
    else:
        lab = _lab(env)
        lab.results_dir = results
    try:
        cmp = lab.compare(names, scenario, seed=seed, parameters=_params(param), smoke=smoke, strategy=strategy,
                          workload_source="trace" if trace else "synthetic", trace=trace)
    finally:
        if created and not keep:
            lab.down()
    from .results import new_run_id

    out = cmp.export(results / new_run_id(f"compare-{scenario}"))
    _out(cmp.to_dict() if as_json else cmp.report() + f"\ncomparison written to {out}", as_json)
    if any(not r.ok for r in cmp.results):
        raise typer.Exit(1)


def _load_cli_extensions() -> None:
    """Feature modules named ``kuberep/cli_<feature>.py`` define ``register(app)`` to add commands."""
    import importlib
    import pkgutil

    import kuberep

    for m in pkgutil.iter_modules(kuberep.__path__):
        if m.name.startswith("cli_"):
            try:
                importlib.import_module(f"kuberep.{m.name}").register(app)
            except Exception as exc:  # noqa: BLE001 - one broken feature must not disable `down`/`doctor`
                print(f"warning: CLI extension {m.name} failed to load: {exc}", file=sys.stderr)


_load_cli_extensions()


def main() -> None:
    try:
        app()
    except KubeREPError as exc:
        if "--json" in sys.argv:
            typer.echo(json.dumps({"ok": False, "error": str(exc), "type": type(exc).__name__,
                                   "hint": getattr(exc, "hint", None)}))
        typer.secho(f"error: {exc}", fg=typer.colors.RED, err=True)
        sys.exit(exc.exit_code)
    except KeyboardInterrupt:
        typer.secho("interrupted", fg=typer.colors.RED, err=True)
        sys.exit(130)
    except Exception as exc:  # noqa: BLE001 - no raw tracebacks for users; -v shows them via logging
        logging.getLogger("kuberep").debug("unhandled error", exc_info=True)
        hint = ""
        name = type(exc).__name__
        if "MaxRetryError" in name or "NewConnectionError" in name or "ConnectionRefused" in str(exc):
            hint = "\n  hint: the environment's API server is not reachable - is it stopped? (`kuberep start`)"
        elif name == "ApiException":
            hint = "\n  hint: the Kubernetes API rejected the request; re-run with -v for details"
        typer.secho(f"error: {name}: {str(exc)[:500]}{hint}", fg=typer.colors.RED, err=True)
        sys.exit(1)


if __name__ == "__main__":
    main()
