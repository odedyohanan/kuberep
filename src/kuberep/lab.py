"""The ``Lab``: primary Python API.

    from kuberep import Lab
    with Lab("scheduler-large-scale") as lab:            # ephemeral: destroyed on exit
        print(lab.run("batch-burst", seed=42).summary())

    lab = Lab("batch-scheduling", persistent=True).up()  # persistent: survives the process
    lab = Lab.attach("batch-scheduling")                  # re-attach later (also via CLI)

Lifecycle levels (narrowest first):
  experiment cleanup   run-labelled objects of one run              (automatic after every run)
  reset()              workload namespace + stack experiment objects (keeps cluster & components)
  remove_component()   one installed component
  stop()/start()       pause the cluster containers (state kept)
  down()               destroy the cluster and forget the environment
"""

from __future__ import annotations

import contextlib
import logging
import re
import shutil
import time
from pathlib import Path
from typing import Any

from . import components as comp_mod
from . import tools
from .backends import BACKENDS, Backend, backend_capabilities
from .catalog import Catalog
from .config import Capability, Experiment, Profile, TopologyRef, TopologySpec
from .errors import CapabilityError, ConfigError, KubeREPError, SafetyError
from .kube import Kube
from .results import ExperimentResult
from .safety import OWNED_SELECTOR, WORKLOAD_NAMESPACE, assert_local_cluster
from .scheduling import get_stack
from .state import CLUSTER_PREFIX, EnvState, set_current, validate_env_name

log = logging.getLogger("kuberep.lab")


class Lab:
    def __init__(
        self,
        profile: str,
        *,
        name: str | None = None,
        overrides: dict[str, Any] | None = None,
        topology: TopologyRef | dict[str, Any] | None = None,
        kubernetes_version: str | None = None,
        persistent: bool = False,
        results_dir: str | Path = "./results",
        catalog: Catalog | None = None,
        kubeconfig: str | Path | None = None,
        allow_existing: bool = False,
    ) -> None:
        self.catalog = catalog or Catalog.load()
        self.profile: Profile = self.catalog.effective_profile(profile, overrides)
        self.name = validate_env_name(name or profile)
        if isinstance(topology, dict):
            topology = TopologyRef.model_validate(topology)
        self.topology: TopologySpec = self.catalog.resolve_topology(self.profile.spec.topology, topology)
        self.kubernetes_version = kubernetes_version or self.profile.spec.kubernetes_version
        if self.kubernetes_version and not re.fullmatch(r"v?\d+\.\d+(\.\d+)?", self.kubernetes_version):
            raise ConfigError(f"invalid Kubernetes version '{self.kubernetes_version}'", hint="e.g. v1.33.1")
        self.persistent = persistent
        self.results_dir = Path(results_dir)
        backend_name = self.profile.spec.backend
        if kubeconfig is not None:
            if not allow_existing:
                raise SafetyError("using a non-KubeREP cluster requires allow_existing=True (--allow-existing)")
            backend_name = "existing"
        elif backend_name == "existing":
            raise ConfigError(f"profile '{profile}' needs an existing cluster: pass kubeconfig + allow_existing")
        self.backend_name = backend_name
        self.capabilities: set[Capability] = backend_capabilities(backend_name, self.topology)
        self._validate_static()
        try:
            self.state = EnvState.load(self.name)
            if self.state.profile != self.profile.metadata.name:
                raise ConfigError(
                    f"environment '{self.name}' already exists with profile '{self.state.profile}'",
                    hint="choose another name (--name) or `kuberep down` it first",
                )
        except KubeREPError as exc:
            if isinstance(exc, ConfigError):
                raise
            self.state = EnvState(
                name=self.name,
                profile=self.profile.metadata.name,
                backend=backend_name,
                cluster_name=f"{CLUSTER_PREFIX}{self.name}",
                kubeconfig="",
            )
            self.state.kubeconfig = str(self.state.dir / "kubeconfig")
        if kubeconfig is not None:
            self.state.dir.mkdir(parents=True, exist_ok=True)
            shutil.copy(Path(kubeconfig).expanduser(), self.state.kubeconfig)
            self.state.cluster_name = f"existing-{self.name}"
        self.backend: Backend = BACKENDS[backend_name](self.state, self.topology, self.kubernetes_version)
        self._kube: Kube | None = None
        self._created_here = False  # set by up(); an ephemeral Lab only destroys what it created

    # ------------------------------------------------------------------ construction

    @classmethod
    def attach(cls, name: str, **kw: Any) -> Lab:
        """Re-attach to a persistent environment created earlier (by API or CLI)."""
        st = EnvState.load(name)
        topo = TopologyRef(inline=TopologySpec.model_validate(st.effective_profile["topology"])) \
            if st.effective_profile.get("topology") else None
        lab = cls(st.profile, name=name, topology=topo, persistent=True, **kw)
        return lab

    def _validate_static(self) -> None:
        """Everything checkable before provisioning: components, capabilities, scenarios."""
        spec = self.profile.spec
        for c in spec.components:
            comp_mod.check_capabilities(self.catalog.component(c), self.capabilities)
        comp_mod.order_components(spec.components, self.catalog)
        if self.backend_name == "kind" and self.topology.virtual_pools:
            raise CapabilityError("backend 'kind' cannot host virtual pools", hint="use backend 'hybrid'")
        if self.backend_name == "kwok" and self.topology.real_pools:
            raise CapabilityError("backend 'kwok' cannot host real pools", hint="use backend 'hybrid'")
        if self.backend_name == "kwok" and self.topology.total() == 0:
            raise ConfigError("a KWOK-only environment needs at least one virtual node")
        if spec.scheduling_stack:
            get_stack(spec.scheduling_stack)

    def check_stack(self, name: str) -> None:
        """Validate a stack name against the registry and this profile (no cluster access)."""
        get_stack(name)
        supported = self.profile.spec.supported_stacks
        if supported and name not in supported:
            raise ConfigError(f"profile '{self.profile.metadata.name}' does not support stack '{name}'",
                              hint=f"supported: {', '.join(supported)}")

    # ------------------------------------------------------------------ properties

    @property
    def kube(self) -> Kube:
        if self._kube is None:
            self._kube = Kube(self.state.kubeconfig)
        return self._kube

    @property
    def kubeconfig(self) -> str:
        return self.state.kubeconfig

    @property
    def stack(self) -> str | None:
        return self.state.stack

    def has(self, cap: Capability | str) -> bool:
        return Capability(cap) in self.capabilities

    # ------------------------------------------------------------------ lifecycle

    def up(self) -> Lab:
        """Create (or resume) the environment and make it ready. Cleans up on failure."""
        tools.set_journal(self.state.dir / "commands.jsonl")
        self.backend.check_prerequisites()
        fresh = not self.backend.exists()
        self._created_here = self._created_here or fresh
        self.state.effective_profile = {
            **self.profile.spec.model_dump(mode="json", exclude={"topology"}),
            "topology": self.topology.model_dump(mode="json"),
        }
        self.state.save()
        set_current(self.name)
        t0 = time.monotonic()
        try:
            if self.state.status == "stopped":
                self.start()
                return self
            self.backend.create()
            if self.backend_name != "existing":
                assert_local_cluster(self.state.kubeconfig)
            self._kube = None
            self.backend.apply_topology()
            self.backend.wait_ready(timeout=600)
            self.kube.ensure_namespace(WORKLOAD_NAMESPACE)
            for c in comp_mod.order_components(self.profile.spec.components, self.catalog):
                self.install_component(c)
            if self.profile.spec.scheduling_stack and not self.state.stack:
                self.use_scheduling_stack(self.profile.spec.scheduling_stack)
            self.state.status = "ready"
            self.state.save()
            log.info("environment %s ready in %.1fs", self.name, time.monotonic() - t0)
            return self
        except BaseException:
            self.state.status = "failed"
            self.state.save()
            if fresh and self.backend_name != "existing":
                log.error("environment creation failed; collecting diagnostics and destroying it")
                with contextlib.suppress(Exception):
                    self.backend.diagnostics(self.state.dir / "failed-diagnostics")
                self.backend.destroy()
                self.state.status = "destroyed"
                self.state.save()
            raise

    def down(self) -> None:
        """Destroy the cluster (never for the 'existing' backend) and forget the environment."""
        tools.set_journal(self.state.dir / "commands.jsonl")
        if self.backend_name == "existing":
            self.reset()
        self.backend.destroy()
        self.state.status = "destroyed"
        self.state.remove()
        from .state import get_current

        if get_current() == self.name:
            set_current(None)

    def stop(self) -> None:
        self.backend.stop()
        self.state.status = "stopped"
        self.state.save()

    def start(self) -> None:
        self.backend.start()
        self._kube = None
        self.backend.wait_ready(timeout=300)
        self.state.status = "ready"
        self.state.save()

    def __enter__(self) -> Lab:
        return self.up()

    def __exit__(self, *exc: Any) -> None:
        if self.persistent:
            return
        if self._created_here:
            self.down()
        else:
            log.warning("leaving environment '%s' in place: it existed before this Lab (destroy it with "
                        "`kuberep down -e %s`)", self.name, self.name)

    # ------------------------------------------------------------------ components

    def install_component(self, name: str) -> comp_mod.ComponentReport:
        comp = self.catalog.component(name)
        comp_mod.check_capabilities(comp, self.capabilities)
        for c in comp.spec.conflicts:
            if c in self.state.components:
                raise ConfigError(f"component '{name}' conflicts with installed '{c}'")
        for dep in comp.spec.depends_on:
            if dep not in self.state.components:
                self.install_component(dep)
        rep = comp_mod.install(self.kube, comp)
        if name not in self.state.components:
            self.state.components.append(name)
        self.state.save()
        log.info("component %s %s ready (%s)", name, comp.spec.version, rep.functional)
        return rep

    def remove_component(self, name: str) -> None:
        comp_mod.uninstall(self.kube, self.catalog.component(name))
        if name in self.state.components:
            self.state.components.remove(name)
        self.state.save()

    # ------------------------------------------------------------------ scheduling stacks

    def use_scheduling_stack(self, name: str, strategy: str = "in-place") -> None:
        """Switch scheduling stack.

        in-place: reset experiment state, uninstall components of the previous stack that the
                  new one does not use, install + functionally verify the new stack's components.
        recreate: destroy and re-create the whole environment from the same profile first
                  (strongest isolation; slower).
        """
        self.check_stack(name)
        stack = get_stack(name)
        for c in stack.COMPONENTS:
            comp_mod.check_capabilities(self.catalog.component(c), self.capabilities)
        if strategy == "recreate":
            prev = self.persistent
            self.down()
            self.__init__(self.profile.metadata.name, name=self.name, persistent=prev,  # type: ignore[misc]
                          results_dir=self.results_dir, catalog=self.catalog,
                          topology=TopologyRef(inline=self.topology))
            self.state.stack = None
            self.up()
        elif strategy != "in-place":
            raise ConfigError("switch strategy must be 'in-place' or 'recreate'")
        from .scheduling.checks import pods_admissible, verify_removed

        check: dict[str, Any] = {"from": self.state.stack, "to": name, "strategy": strategy, "removed": [],
                                 "leftovers": [], "clean": True, "fallback": None}
        self.reset()
        if self.state.stack and self.state.stack != name:
            old = get_stack(self.state.stack)
            removed = []
            for c in reversed(old.COMPONENTS):
                if c not in stack.COMPONENTS and c not in self.profile.spec.components and c in self.state.components:
                    self.remove_component(c)
                    removed.append(c)
            check["removed"] = removed
            # K-ARCH-13: prove the previous stack is really gone (webhooks, CRDs, namespaces, deployments,
            # pods still using its scheduler). A leftover fail-closed webhook or scheduler would contaminate
            # the next results, so fall back to a clean re-creation instead of continuing in place.
            sched = old.SCHEDULER_NAME if old.SCHEDULER_NAME != stack.SCHEDULER_NAME else None
            for c in removed:
                check["leftovers"] += verify_removed(self.kube, self.catalog.component(c),
                                                     sched if c == removed[-1] else None)
            if check["leftovers"]:
                log.warning("in-place switch left %s behind; recreating the environment", check["leftovers"])
                check.update(clean=False, fallback="recreate")
                self.state.stack = None
                self.use_scheduling_stack(name, strategy="recreate")
                self._switch_check = {**check, "recreate": getattr(self, "_switch_check", None)}
                self._last_switch = "recreate (fallback from in-place)"
                return
        for c in comp_mod.order_components(stack.COMPONENTS, self.catalog):
            if c not in self.state.components or not comp_mod.is_installed(self.kube, self.catalog.component(c)):
                self.install_component(c)
            else:
                comp_mod.verify(self.kube, self.catalog.component(c))
        # A removed component must not leave a fail-closed webhook behind (e.g. Kueue's pod webhook):
        # prove pods are still admissible before declaring the switch done.
        pods_admissible(self.kube, WORKLOAD_NAMESPACE)
        check["pods_admissible"] = True
        self._switch_check = check
        self.state.stack = name
        self.state.save()
        self._last_switch = strategy

    # ------------------------------------------------------------------ experiments

    def reset(self) -> None:
        """Remove experiment state: workload namespace contents and owned priority classes."""
        kube = self.kube
        if kube.namespace_exists(WORKLOAD_NAMESPACE):
            kube.kubectl("delete", "namespace", WORKLOAD_NAMESPACE, "--wait=true", "--timeout=180s",
                         check=False, timeout=240)
            kube.wait_for("workload namespace deletion", lambda: not kube.namespace_exists(WORKLOAD_NAMESPACE),
                          timeout=240)
        if self.state.stack:
            from .scheduling.base import RenderContext

            get_stack(self.state.stack).teardown(kube, RenderContext(namespace=WORKLOAD_NAMESPACE, run_id="*"))
        kube.kubectl("delete", "priorityclass", "-l", OWNED_SELECTOR, "--ignore-not-found", check=False)
        kube.ensure_namespace(WORKLOAD_NAMESPACE)

    def run(
        self,
        scenario: str,
        *,
        seed: int | None = None,
        parameters: dict[str, Any] | None = None,
        smoke: bool = False,
        timeout: float | None = None,
        workload_source: str = "synthetic",
        trace: str | None = None,
        workload_file: str | None = None,
        reset_before_run: bool = False,
        name: str | None = None,
        collectors: list[str] | None = None,
        experiment: dict[str, Any] | None = None,
    ) -> ExperimentResult:
        """Run a catalog scenario; returns an ExperimentResult (never a fabricated success).

        ``seed=None`` generates a seed and records it. Refuses to start while objects of an earlier
        run remain (pass ``reset_before_run=True``). See ``kuberep.execution.execute``.
        """
        from .execution import execute

        return execute(self, scenario, seed=seed, parameters=parameters, smoke=smoke, timeout=timeout,
                       workload_source=workload_source, trace=trace, workload_file=workload_file,
                       reset_before_run=reset_before_run, name=name, collectors=collectors, experiment=experiment)

    def _resolve_trace(self, sc: Any, params: dict[str, Any], source: str,
                       trace: str | None) -> tuple[str, str | None]:
        """Reconcile ``workload_source``/``trace`` with a scenario ``trace`` parameter and fail early
        (before touching the cluster) if the trace is unknown or a remote trace is not fetched."""
        if trace and "trace" in sc.spec.parameters:
            params["trace"] = trace
        if source == "trace" and not trace:
            trace = params.get("trace")
        elif source == "synthetic" and params.get("trace"):
            source, trace = "trace", str(params["trace"])
        if source == "trace":
            if sc.spec.type != "batch":
                raise ConfigError(f"scenario '{sc.metadata.name}' (type {sc.spec.type}) cannot replay traces")
            if not trace:
                raise ConfigError("workload source 'trace' requires a trace name", hint="kuberep traces list")
            from .traces import store

            store.require_local(self.catalog.trace(trace), self.catalog.trace_dirs.get(trace))
        return source, trace

    def compare(self, stacks: list[str], scenario: str, *, seed: int | None = None,
                parameters: dict[str, Any] | None = None, smoke: bool = False,
                strategy: str = "in-place", timeout: float | None = None,
                workload_source: str = "synthetic", trace: str | None = None):
        """Run the same seeded scenario on each stack (reset between runs) and compare."""
        import secrets

        from .compare import Comparison

        if len(set(stacks)) != len(stacks):
            raise ConfigError("duplicate stacks in comparison")
        seed = seed if seed is not None else secrets.randbelow(2**31)
        results = []
        for s in stacks:
            self.use_scheduling_stack(s, strategy=strategy)
            results.append(self.run(scenario, seed=seed, parameters=parameters, smoke=smoke, timeout=timeout,
                                    workload_source=workload_source, trace=trace, name=f"{scenario}-{s}",
                                    reset_before_run=True))
        return Comparison(results, strategy=strategy)

    @classmethod
    def from_experiment(cls, exp: Experiment, **kw: Any) -> Lab:
        env = exp.environment
        lab = cls(env.profile, name=env.name, topology=exp.topology, kubernetes_version=env.kubernetes_version,
                  results_dir=exp.artifacts.directory, persistent=exp.execution.keep_environment, **kw)
        if env.backend and env.backend != lab.backend_name:
            raise ConfigError(f"experiment requests backend '{env.backend}' but profile uses '{lab.backend_name}'")
        return lab

    def run_experiment(self, exp: Experiment) -> ExperimentResult:
        if exp.scheduling.stack and exp.scheduling.stack != self.state.stack:
            self.use_scheduling_stack(exp.scheduling.stack, strategy=exp.scheduling.switch_strategy)
        return self.run(
            exp.workload.scenario, seed=exp.workload.seed, parameters=exp.workload.parameters,
            smoke=exp.execution.smoke, timeout=exp.execution.timeout, workload_source=exp.workload.source,
            trace=exp.workload.trace, workload_file=exp.workload.file,
            reset_before_run=exp.execution.reset_before_run, name=exp.metadata.name,
            collectors=exp.observability.collectors, experiment=exp.model_dump(mode="json"),
        )

    # ------------------------------------------------------------------ introspection

    def status(self) -> dict[str, Any]:
        info: dict[str, Any] = {
            "name": self.name, "profile": self.profile.metadata.name, "backend": self.backend_name,
            "status": self.state.status, "stack": self.state.stack, "components": self.state.components,
            "kubeconfig": self.state.kubeconfig, "capabilities": sorted(c.value for c in self.capabilities),
        }
        if self.state.deployed:
            info["deployed"] = [{k: d.get(k) for k in ("name", "namespace", "image")} for d in self.state.deployed]
        if self.state.status == "ready":
            try:
                nodes = self.kube.nodes()
                info["nodes"] = {"total": len(nodes), "virtual": sum(
                    1 for n in nodes if (n.metadata.labels or {}).get("type") == "kwok")}
                info["kubernetes_server"] = self.kube.server_version()
            except Exception as exc:  # noqa: BLE001
                info["api_error"] = str(exc)
        return info

    def diagnostics(self, out: str | Path) -> list[str]:
        return self.kube.dump_diagnostics(Path(out), namespaces=[WORKLOAD_NAMESPACE])

    def deploy(self, path: str | Path, *, build: bool = True, wait: bool = True, timeout: float | None = None,
               dry_run: bool = False) -> dict[str, Any]:
        """Build, kind-load, apply and wait for a component directory with a ``kuberep-component.yaml``.

        Returns the deployment record (image ID, rendered-manifest checksum, timings); it is kept in
        the environment state and copied into the artifacts of every later run. See kuberep.deploy.
        """
        from .deploy import deploy

        rec = deploy(self, Path(path), build=build, wait=wait, timeout=timeout, dry_run=dry_run)
        if not dry_run:
            self.state.deployed = [d for d in self.state.deployed if d.get("name") != rec["name"]] + [rec]
            self.state.save()
        return rec

    def undeploy(self, name: str, *, keep_crds: bool = False) -> dict[str, Any]:
        """Delete a deployed component (objects from its rendered manifests, CRDs, its namespace)."""
        from .deploy import undeploy

        out = undeploy(self, name, keep_crds=keep_crds)
        self.state.deployed = [d for d in self.state.deployed if d.get("name") != name]
        self.state.save()
        return out

    def test(self, component: str | None = None, *, scenarios: list[str] | None = None,
             parameters: dict[str, Any] | None = None) -> list[ExperimentResult]:
        """Run the scenarios a deployed component declares (``spec.test.scenarios``).

        Returns one result per (component, scenario); check them with ``all(r.ok for r in results)``
        or ``r.assert_success()``.
        """
        targets = [d for d in self.state.deployed if component is None or d.get("name") == component]
        if not targets:
            raise ConfigError(f"no deployed component{' named ' + repr(component) if component else 's'} "
                              f"in environment '{self.name}'", hint="`kuberep deploy PATH` / lab.deploy(path) first")
        results = []
        for d in targets:
            names = scenarios or (d.get("test") or {}).get("scenarios") or []
            if not names:
                raise ConfigError(f"component '{d['name']}' declares no test scenarios",
                                  hint="add spec.test.scenarios to its kuberep-component.yaml or pass scenarios=")
            for s in names:
                params = {"component": d["name"], **(parameters or {})}
                results.append(self.run(s, parameters=params, name=f"{s}-{d['name']}"))
        return results


def _version() -> str:
    try:
        from importlib.metadata import version

        return version("kuberep")
    except Exception:  # noqa: BLE001
        return "unknown"
