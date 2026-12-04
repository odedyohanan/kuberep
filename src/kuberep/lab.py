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
import time
import uuid
from pathlib import Path
from typing import Any

from . import components as comp_mod
from . import tools
from .backends import BACKENDS, Backend, backend_capabilities
from .catalog import Catalog
from .config import Capability, Experiment, Metadata, Profile, ProfileSpec, TopologyRef, TopologySpec
from .errors import CapabilityError, ComponentError, ConfigError, KubeREPError, SafetyError
from .kube import Kube
from .results import ArtifactWriter, ExperimentResult, host_info, new_run_id
from .safety import OWNED_SELECTOR, WORKLOAD_NAMESPACE, assert_local_cluster
from .scenarios import RUNNERS, RunContext
from .scheduling import get_stack
from .state import CLUSTER_PREFIX, EnvState, envs_dir, set_current, validate_env_name

log = logging.getLogger("kuberep.lab")


class Lab:
    """One KubeREP environment.

    Ownership rules (see docs/backends.md):
      * ``Lab(profile, ...)`` always describes a *new* environment. It refuses a name that already
        has state (use :meth:`attach`) and refuses to adopt a cluster it did not create.
      * ``Lab.attach(name)`` rebuilds the handle from ``state.json`` alone (backend, cluster,
        kubeconfig, uid, persisted effective profile) - the catalog is not needed for lifecycle ops.
      * A lab destroys only what it created: ``__exit__`` downs the env only if this instance
        provisioned it and it is not persistent; ``down()`` verifies the env uid stored in the cluster.
      * Constructing a Lab has no filesystem or cluster side effects; ``up()`` does everything.
    """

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
        context: str | None = None,
        allow_existing: bool = False,
        allow_component_install: bool = False,
    ) -> None:
        self.catalog = catalog or Catalog.load()
        prof: Profile = self.catalog.effective_profile(profile, overrides)
        env_name = validate_env_name(name or profile)
        if EnvState.exists(env_name):
            st = EnvState.load(env_name)
            if st.status != "destroyed":
                raise ConfigError(
                    f"environment '{env_name}' already exists (profile '{st.profile}', status '{st.status}')",
                    hint=f"re-attach with Lab.attach('{env_name}') / `--env {env_name}`, choose another name, "
                    f"or `kuberep down -e {env_name}` first",
                )
        if isinstance(topology, dict):
            topology = TopologyRef.model_validate(topology)
        topo = self.catalog.resolve_topology(prof.spec.topology, topology)
        version = _normalize_version(kubernetes_version or prof.spec.kubernetes_version)
        backend_name = prof.spec.backend
        if kubeconfig is not None:
            if not allow_existing:
                raise SafetyError("using a non-KubeREP cluster requires allow_existing=True (--allow-existing)")
            if not context:
                raise ConfigError("an existing cluster must be selected explicitly with a context (--context)",
                                  hint="list contexts with `kubectl config get-contexts --kubeconfig FILE`")
            backend_name = "existing"
        elif backend_name == "existing":
            raise ConfigError(f"profile '{profile}' needs an existing cluster: pass kubeconfig, context and "
                              "allow_existing")
        state = EnvState(
            name=env_name,
            profile=prof.metadata.name,
            backend=backend_name,
            cluster_name=f"existing-{env_name}" if backend_name == "existing" else f"{CLUSTER_PREFIX}{env_name}",
            kubeconfig=str(envs_dir() / env_name / "kubeconfig"),
            persistent=persistent,
            kubernetes_version=version,
            context=context if backend_name == "existing" else None,
            allow_component_install=allow_component_install if backend_name == "existing" else True,
        )
        self._configure(prof, topo, state, persistent=persistent, results_dir=results_dir)
        self._existing_source: Path | None = Path(kubeconfig).expanduser() if kubeconfig is not None else None
        self._validate_static()

    def _configure(self, profile: Profile, topology: TopologySpec, state: EnvState, *, persistent: bool,
                   results_dir: str | Path) -> None:
        self.profile = profile
        self.name = state.name
        self.backend_name = state.backend
        if self.backend_name == "existing" and topology.pools:
            log.info("ignoring topology pools for 'existing' backend: KubeREP never re-topologizes foreign clusters")
            topology = TopologySpec(pools=[])
        self.topology = topology
        self.kubernetes_version = state.kubernetes_version
        self.persistent = persistent
        self.results_dir = Path(results_dir)
        self.capabilities: set[Capability] = backend_capabilities(self.backend_name, self.topology)
        self.state = state
        self.backend: Backend = BACKENDS[self.backend_name](state, topology, state.kubernetes_version)
        self._kube: Kube | None = None
        self._uid_checked = False
        self._created = False  # True only if this instance provisioned the cluster
        self._attached = False
        self._existing_source = None

    # ------------------------------------------------------------------ construction

    @classmethod
    def attach(cls, name: str, *, catalog: Catalog | None = None, results_dir: str | Path = "./results") -> Lab:
        """Re-attach to an environment created earlier (by API or CLI), from its state alone.

        The persisted effective profile (overrides, topology, Kubernetes version, backend) is used,
        not the current catalog, so lifecycle commands keep working if the catalog changed or a
        custom catalog directory is no longer on ``KUBEREP_CATALOG_PATH``.
        """
        st = EnvState.load(name)
        lab = cls.__new__(cls)
        if catalog is None:
            try:
                catalog = Catalog.load()
            except KubeREPError as exc:
                log.warning("catalog not loadable (%s); lifecycle commands still work", exc)
                catalog = Catalog()
        lab.catalog = catalog
        profile, topo = _profile_from_state(st, catalog)
        lab._configure(profile, topo, st, persistent=True, results_dir=results_dir)
        lab._attached = True
        return lab

    @property
    def created(self) -> bool:
        """Whether this Lab instance provisioned its cluster (and may therefore tear it down on exit)."""
        return self._created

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
        if spec.scheduling_stack:
            get_stack(spec.scheduling_stack)

    # ------------------------------------------------------------------ properties

    @property
    def kube(self) -> Kube:
        """Kubernetes access for this env. For managed envs re-asserts loopback + env uid."""
        if self._kube is None:
            if self.backend_name != "existing":
                assert_local_cluster(self.state.kubeconfig)
            self._kube = Kube(self.state.kubeconfig)
            if self.backend_name != "existing" and self.state.status == "ready" and not self._uid_checked:
                self._verify_uid(self._kube)
        return self._kube

    @property
    def kubeconfig(self) -> str:
        return self.state.kubeconfig

    @property
    def stack(self) -> str | None:
        return self.state.stack

    def has(self, cap: Capability | str) -> bool:
        return Capability(cap) in self.capabilities

    def _verify_uid(self, kube: Kube, *, required: bool = False) -> None:
        """The cluster must carry this env's uid (ConfigMap kube-system/kuberep-env).

        Unreachable API: skipped unless ``required``. Missing marker (env created by an older
        KubeREP): adopted with a warning, since state and cluster name already match.
        """
        try:
            marker = kube.read_env_marker()
        except Exception as exc:  # noqa: BLE001 - stopped cluster, connection refused, ...
            if required:
                raise SafetyError(f"cannot verify that the cluster belongs to environment '{self.name}': {exc}") \
                    from exc
            return
        if marker is None:
            log.warning("cluster %s has no KubeREP env marker; recording uid %s", self.state.cluster_name,
                        self.state.uid)
            kube.write_env_marker(self.name, self.state.uid)
        elif marker.get("uid") != self.state.uid:
            raise SafetyError(
                f"cluster {self.state.cluster_name} belongs to another KubeREP environment "
                f"(uid {marker.get('uid')}, env '{marker.get('env')}'), not to '{self.name}' (uid {self.state.uid})",
                hint="it was probably created from another KUBEREP_HOME; KubeREP will not adopt or destroy it",
            )
        self._uid_checked = True

    # ------------------------------------------------------------------ lifecycle

    def up(self) -> Lab:
        """Create (or resume) the environment and make it ready. Cleans up what it created on failure."""
        tools.set_journal(self.state.dir / "commands.jsonl")
        if self.backend_name == "existing":
            return self._up_existing()
        self.backend.check_prerequisites()
        exists = self.backend.exists()
        if exists and not self._attached:
            raise SafetyError(
                f"a cluster named '{self.state.cluster_name}' already exists but is not recorded as environment "
                f"'{self.name}' in this KUBEREP_HOME",
                hint="it may belong to another KUBEREP_HOME or an interrupted run; choose another --name, or remove "
                "it yourself (e.g. `kind delete cluster --name ...`) if you are sure it is stale",
            )
        if exists and self.state.status == "stopped":
            self.start()
            return self
        fresh = not exists
        if fresh:
            self.preflight()
            self.state.uid = uuid.uuid4().hex  # a new cluster gets a new identity
        self.state.effective_profile = {
            **self.profile.spec.model_dump(mode="json", exclude={"topology"}),
            "topology": self.topology.model_dump(mode="json"),
        }
        if fresh and not self.kubernetes_version:
            self.kubernetes_version = self.backend.default_kubernetes_version()
        self.state.kubernetes_version = self.kubernetes_version
        self.state.status = "creating" if fresh else self.state.status
        self.state.save()
        set_current(self.name)
        t0 = time.monotonic()
        try:
            if fresh:
                self._created = True
            self.backend.create()
            assert_local_cluster(self.state.kubeconfig)
            self._kube = None
            kube = Kube(self.state.kubeconfig)
            if fresh:
                kube.write_env_marker(self.name, self.state.uid)
            else:
                self._verify_uid(kube, required=True)
            self.backend.apply_topology()
            self.backend.wait_ready(timeout=600)
            self.kube.ensure_namespace(WORKLOAD_NAMESPACE)
            for c in comp_mod.order_components(self.profile.spec.components, self.catalog):
                if c not in self.state.components:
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
            if fresh:
                log.error("environment creation failed; collecting diagnostics and destroying it")
                with contextlib.suppress(Exception):
                    self.backend.diagnostics(self.state.dir / "failed-diagnostics")
                self.backend.destroy()
                self._created = False
                self.state.status = "destroyed"
                self.state.save()
            raise

    def _up_existing(self) -> Lab:
        """Register (first time) and verify a user-supplied cluster. Never creates or destroys it."""
        self.backend.check_prerequisites()
        if self._existing_source is not None:
            self.backend.register(self._existing_source, self.state.context)  # type: ignore[attr-defined]
            self._existing_source = None
        self.backend.create()
        self.state.effective_profile = {
            **self.profile.spec.model_dump(mode="json", exclude={"topology"}),
            "topology": self.topology.model_dump(mode="json"),
        }
        self.state.save()
        set_current(self.name)
        self._kube = None
        try:
            self.backend.wait_ready(timeout=60)
            self.kube.ensure_namespace(WORKLOAD_NAMESPACE)
            for c in comp_mod.order_components(self.profile.spec.components, self.catalog):
                if c not in self.state.components:
                    self.install_component(c)
            if self.profile.spec.scheduling_stack and not self.state.stack:
                self.use_scheduling_stack(self.profile.spec.scheduling_stack)
        except BaseException:
            self.state.status = "failed"
            self.state.save()
            raise
        self.state.status = "ready"
        self.state.save()
        return self

    def preflight(self) -> dict[str, Any]:
        """Estimate container memory for this environment and compare with free Docker memory.

        Raises PrerequisiteError with an actionable hint if it clearly cannot fit; never blocks
        when the estimate or the Docker capacity is unknown.
        """
        from .resources import preflight

        if self.backend_name == "existing":
            return {"result": "not-applicable"}
        report = preflight(self.backend_name, self.topology, self.profile.spec.resources)
        log.info("resource pre-flight: %s", report)
        return report

    def down(self) -> None:
        """Destroy the cluster (never for the 'existing' backend) and forget the environment.

        For managed envs the cluster's uid marker is verified first (when the API is reachable);
        a cluster that belongs to another environment is never destroyed.
        """
        tools.set_journal(self.state.dir / "commands.jsonl")
        if self.backend_name == "existing":
            self._cleanup_existing()
        else:
            if self.backend.exists():
                try:
                    self._verify_uid(Kube(self.state.kubeconfig))
                except SafetyError:
                    raise
                except Exception as exc:  # noqa: BLE001 - kubeconfig missing/unreadable: rely on state
                    log.info("uid check skipped: %s", exc)
            self.backend.destroy()
        self._created = False
        self.state.status = "destroyed"
        self.state.remove()
        from .state import get_current

        if get_current() == self.name:
            set_current(None)

    def _cleanup_existing(self) -> None:
        """Best effort: remove only what KubeREP put into a foreign cluster (owned objects/releases)."""
        try:
            self.reset(recreate_namespace=False)
        except Exception as exc:  # noqa: BLE001 - never block forgetting a registration
            log.warning("could not clean KubeREP objects from the existing cluster: %s", exc)
        for c in reversed(list(self.state.components)):
            if self.state.component_owners.get(c) == "kuberep":
                try:
                    self.remove_component(c)
                except Exception as exc:  # noqa: BLE001
                    log.warning("could not remove component %s: %s", c, exc)

    def stop(self) -> None:
        if self.backend_name != "existing":
            self._verify_uid(Kube(self.state.kubeconfig))  # tolerates an unreachable API
        self.backend.stop()
        self.state.status = "stopped"
        self.state.save()

    def start(self) -> None:
        self.backend.start()
        self._kube = None
        self.backend.wait_ready(timeout=300)
        self._verify_uid(Kube(self.state.kubeconfig), required=self.backend_name != "existing")
        self.state.status = "ready"
        self.state.save()

    def __enter__(self) -> Lab:
        return self.up()

    def __exit__(self, *exc: Any) -> None:
        if not self.persistent and self._created:
            self.down()

    # ------------------------------------------------------------------ components

    def _owns_component(self, name: str) -> bool:
        owner = self.state.component_owners.get(name)
        if owner is not None:
            return owner == "kuberep"
        # Components recorded before ownership tracking: in a KubeREP-created cluster they are ours.
        return self.backend_name != "existing" and name in self.state.components

    def install_component(self, name: str, *, adopt_preexisting: bool = False) -> comp_mod.ComponentReport:
        """Install + verify a catalog component.

        On an 'existing' cluster this needs ``allow_component_install`` and refuses to touch a
        component that is already present but was not installed by KubeREP (with
        ``adopt_preexisting`` such a component is only verified and recorded as 'preexisting').
        """
        comp = self.catalog.component(name)
        comp_mod.check_capabilities(comp, self.capabilities)
        for c in comp.spec.conflicts:
            if c in self.state.components:
                raise ConfigError(f"component '{name}' conflicts with installed '{c}'")
        if self.backend_name == "existing" and not self._owns_component(name):
            present = comp_mod.detect_present(self.kube, comp)
            if present:
                if adopt_preexisting and comp_mod.is_installed(self.kube, comp):
                    rep = comp_mod.ComponentReport(name, comp.spec.version)
                    rep.functional = comp_mod.verify(self.kube, comp)
                    self._record_component(name, "preexisting")
                    return rep
                raise ComponentError(
                    f"component '{name}' is already present in the existing cluster but was not installed by "
                    f"KubeREP ({', '.join(present)})",
                    hint="KubeREP never upgrades, overwrites or removes components it does not own",
                )
            if not self.state.allow_component_install:
                raise SafetyError(
                    f"installing '{name}' into a cluster KubeREP does not own needs explicit consent",
                    hint="register the cluster with --allow-component-install",
                )
        for dep in comp.spec.depends_on:
            if dep not in self.state.components:
                self.install_component(dep, adopt_preexisting=adopt_preexisting)
        rep = comp_mod.install(self.kube, comp)
        self._record_component(name, "kuberep")
        log.info("component %s %s ready (%s)", name, comp.spec.version, rep.functional)
        return rep

    def _record_component(self, name: str, owner: str) -> None:
        if name not in self.state.components:
            self.state.components.append(name)
        self.state.component_owners[name] = owner
        self.state.save()

    def remove_component(self, name: str) -> None:
        if name in self.state.components and not self._owns_component(name):
            raise SafetyError(f"component '{name}' was not installed by KubeREP; refusing to remove it")
        comp_mod.uninstall(self.kube, self.catalog.component(name), foreign_cluster=self.backend_name == "existing")
        if name in self.state.components:
            self.state.components.remove(name)
        self.state.component_owners.pop(name, None)
        self.state.save()

    # ------------------------------------------------------------------ scheduling stacks

    def use_scheduling_stack(self, name: str, strategy: str = "in-place") -> None:
        """Switch scheduling stack.

        in-place: reset experiment state, uninstall components of the previous stack that the
                  new one does not use, install + functionally verify the new stack's components.
        recreate: destroy and re-create the whole environment from the same persisted environment
                  spec (profile incl. overrides, topology, Kubernetes version) first (strongest
                  isolation; slower). Refused for 'existing' clusters and when components were
                  deployed with ``deploy()`` (they could not be restored).
        """
        stack = get_stack(name)
        supported = self.profile.spec.supported_stacks
        if supported and name not in supported:
            raise ConfigError(f"profile '{self.profile.metadata.name}' does not support stack '{name}'",
                              hint=f"supported: {', '.join(supported)}")
        for c in stack.COMPONENTS:
            comp_mod.check_capabilities(self.catalog.component(c), self.capabilities)
        if strategy == "recreate":
            self._recreate()
        elif strategy != "in-place":
            raise ConfigError("switch strategy must be 'in-place' or 'recreate'")
        self.reset()
        if self.state.stack and self.state.stack != name:
            old = get_stack(self.state.stack)
            for c in reversed(old.COMPONENTS):
                if (c not in stack.COMPONENTS and c not in self.profile.spec.components
                        and c in self.state.components and self._owns_component(c)):
                    self.remove_component(c)
        for c in comp_mod.order_components(stack.COMPONENTS, self.catalog):
            if c not in self.state.components or not comp_mod.is_installed(self.kube, self.catalog.component(c)):
                self.install_component(c, adopt_preexisting=True)
            else:
                comp_mod.verify(self.kube, self.catalog.component(c))
        self.state.stack = name
        self.state.save()
        self._last_switch = strategy

    def _recreate(self) -> None:
        if self.backend_name == "existing":
            raise ConfigError("strategy 'recreate' is not possible for an existing cluster (KubeREP never "
                              "destroys it)", hint="use strategy 'in-place'")
        if self.state.deployed:
            raise ConfigError("strategy 'recreate' would lose components deployed with `kuberep deploy` "
                              f"({', '.join(d.get('name', '?') for d in self.state.deployed)})",
                              hint="use 'in-place', or redeploy them after recreating")
        try:
            old_version = self.kube.server_version()
        except Exception:  # noqa: BLE001
            old_version = None
        old = self.state
        new_state = EnvState(name=old.name, profile=old.profile, backend=old.backend,
                             cluster_name=old.cluster_name, kubeconfig=old.kubeconfig,
                             persistent=old.persistent, kubernetes_version=old.kubernetes_version)
        profile, topology, persistent, results = self.profile, self.topology, self.persistent, self.results_dir
        self.down()
        self._configure(profile, topology, new_state, persistent=persistent, results_dir=results)
        self.up()
        new_version = self.kube.server_version()
        if old_version and new_version != old_version:
            raise KubeREPError(f"recreated environment runs Kubernetes {new_version}, previous one {old_version}",
                               hint="results of the two stacks would not be comparable")

    # ------------------------------------------------------------------ experiments

    def reset(self, *, recreate_namespace: bool = True) -> None:
        """Remove experiment state: workload namespace contents and owned priority classes.

        Only KubeREP-owned objects are touched: the workload namespace is deleted only if it
        carries the ownership label, priority classes only by the ownership selector.
        """
        from .safety import assert_owned

        kube = self.kube
        if kube.namespace_exists(WORKLOAD_NAMESPACE):
            assert_owned(kube.core.read_namespace(WORKLOAD_NAMESPACE).metadata.labels,
                         f"namespace {WORKLOAD_NAMESPACE}")
            kube.kubectl("delete", "namespace", WORKLOAD_NAMESPACE, "--wait=true", "--timeout=180s",
                         check=False, timeout=240)
            kube.wait_for("workload namespace deletion", lambda: not kube.namespace_exists(WORKLOAD_NAMESPACE),
                          timeout=240)
        if self.state.stack:
            from .scheduling.base import RenderContext

            get_stack(self.state.stack).teardown(kube, RenderContext(namespace=WORKLOAD_NAMESPACE, run_id="*"))
        kube.kubectl("delete", "priorityclass", "-l", OWNED_SELECTOR, "--ignore-not-found", check=False)
        if recreate_namespace:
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
        reset_before_run: bool = False,
        name: str | None = None,
        effective_config: dict[str, Any] | None = None,
    ) -> ExperimentResult:
        sc = self.catalog.scenario(scenario)
        missing = set(sc.spec.requires_capabilities) - self.capabilities
        if missing:
            raise CapabilityError(
                f"scenario '{scenario}' requires {sorted(m.value for m in missing)}, which backend "
                f"'{self.backend_name}' does not provide",
                hint="e.g. real network measurements need real containers (kind/hybrid), not KWOK-only",
            )
        params = sc.resolve_parameters(parameters, smoke=smoke)
        for c in sc.spec.requires_components:
            if c not in self.state.components:
                raise ConfigError(f"scenario '{scenario}' requires component '{c}'",
                                  hint=f"kuberep component install {c}")
        runner_cls = RUNNERS.get(sc.spec.type)
        if runner_cls is None:
            raise ConfigError(f"no runner for scenario type '{sc.spec.type}'")
        if sc.spec.type == "batch" and not self.state.stack:
            self.use_scheduling_stack(self.profile.spec.scheduling_stack or "default")
        if reset_before_run:
            self.reset()
        self.kube.ensure_namespace(WORKLOAD_NAMESPACE)
        run_id = new_run_id(name or scenario)
        art = ArtifactWriter(self.results_dir, run_id)
        tools.set_journal(art.path("commands.jsonl"))
        stack = get_stack(self.state.stack) if self.state.stack else None
        ctx = RunContext(
            kube=self.kube, scenario=sc, params=params, seed=seed, run_id=run_id, namespace=WORKLOAD_NAMESPACE,
            timeout=float(timeout or sc.spec.timeout), capabilities=self.capabilities, topology=self.topology,
            artifacts=art, stack=stack, env_dir=self.state.dir, workload_source=workload_source, trace=trace,
            deployed=self.state.deployed, backend=self.backend,
        )
        self._write_context_artifacts(art, sc.metadata.name, params, seed, effective_config, workload_source, trace)
        runner = runner_cls()
        started = time.time()
        result = ExperimentResult(id=run_id, name=name or scenario, scenario=scenario,
                                  profile=self.profile.metadata.name, stack=self.state.stack,
                                  status="failed", started=started, ended=started)
        interrupted = False
        try:
            out = runner.run(ctx)
            result.status, result.metrics, result.error = out.status, out.metrics, out.error
            result.semantic_notes, result.limitations = out.semantic_notes, out.limitations
            result.inputs = {**out.inputs, "parameters": params, "switch_strategy": getattr(self, "_last_switch", None)}
            result.details = out.details
        except KeyboardInterrupt:
            interrupted = True
            result.status, result.error = "interrupted", "interrupted by user"
        except KubeREPError as exc:
            result.status, result.error = "failed", str(exc)
        except Exception as exc:  # noqa: BLE001 - never return fabricated success
            result.status, result.error = "failed", f"{type(exc).__name__}: {exc}"
        finally:
            result.ended = time.time()
            if result.status != "succeeded":
                try:
                    self.kube.dump_diagnostics(art.dir / "diagnostics", namespaces=[WORKLOAD_NAMESPACE])
                except Exception as exc:  # noqa: BLE001
                    log.warning("diagnostics collection failed: %s", exc)
            try:
                runner.cleanup(ctx)
            except Exception as exc:  # noqa: BLE001
                result.limitations.append(f"cleanup failed: {exc}")
            art.metrics(result.metrics)
            art.finalize(result)
            tools.set_journal(self.state.dir / "commands.jsonl")
        if interrupted:
            raise KeyboardInterrupt
        return result

    def _write_context_artifacts(self, art: ArtifactWriter, scenario: str, params: dict[str, Any],
                                 seed: int | None, effective: dict[str, Any] | None, source: str,
                                 trace: str | None) -> None:
        from .topology import summarize

        kube = self.kube
        art.yaml("effective-config.yaml", effective or {
            "profile": self.profile.model_dump(mode="json"),
            "scenario": scenario, "parameters": params, "seed": seed, "stack": self.state.stack,
            "workload_source": source, "trace": trace,
        })
        art.json("environment.json", {
            "host": host_info(), "backend": self.backend.describe(), "kubernetes_server": kube.server_version(),
            "tools": {t: tools.tool_version(t) for t in ("kind", "kwokctl", "kubectl", "helm", "docker")},
            "environment": self.name,
        })
        comps = {}
        for c in self.state.components:
            spec = self.catalog.component(c).spec
            comps[c] = {"version": spec.version, "upstream": spec.upstream, "install": spec.install.model_dump(
                exclude_defaults=True), "images": spec.images}
        art.json("dependency-versions.json", {"components": comps, "kuberep": _version()})
        art.yaml("topology.yaml", {"pools": summarize(self.topology)})

    def compare(self, stacks: list[str], scenario: str, *, seed: int | None = None,
                parameters: dict[str, Any] | None = None, smoke: bool = False,
                strategy: str = "in-place", timeout: float | None = None,
                workload_source: str = "synthetic", trace: str | None = None):
        from .compare import Comparison

        results = []
        for s in stacks:
            self.use_scheduling_stack(s, strategy=strategy)
            results.append(self.run(scenario, seed=seed, parameters=parameters, smoke=smoke, timeout=timeout,
                                    workload_source=workload_source, trace=trace, name=f"{scenario}-{s}"))
        return Comparison(results, strategy=strategy)

    @classmethod
    def from_experiment(cls, exp: Experiment, **kw: Any) -> Lab:
        """New Lab for an experiment, or the already existing environment it names (never adopted
        silently: profile, backend and topology must match)."""
        env = exp.environment
        name = env.name or env.profile
        if EnvState.exists(name) and EnvState.load(name).status != "destroyed":
            lab = cls.attach(name, catalog=kw.get("catalog"), results_dir=exp.artifacts.directory)
            if lab.profile.metadata.name != env.profile:
                raise ConfigError(f"environment '{name}' runs profile '{lab.profile.metadata.name}', "
                                  f"experiment wants '{env.profile}'", hint="set environment.name")
            if exp.topology is not None:
                wanted = lab.catalog.resolve_topology(lab.catalog.profile(env.profile).spec.topology, exp.topology)
                if wanted != lab.topology:
                    raise ConfigError(f"environment '{name}' has a different topology than the experiment",
                                      hint=f"`kuberep down -e {name}` first, or set environment.name")
            if env.kubernetes_version and env.kubernetes_version != lab.kubernetes_version:
                raise ConfigError(f"environment '{name}' uses Kubernetes {lab.kubernetes_version}, experiment "
                                  f"wants {env.kubernetes_version}")
        else:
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
            trace=exp.workload.trace, reset_before_run=exp.execution.reset_before_run, name=exp.metadata.name,
            effective_config=exp.model_dump(mode="json"),
        )

    # ------------------------------------------------------------------ introspection

    def status(self) -> dict[str, Any]:
        info: dict[str, Any] = {
            "name": self.name, "profile": self.profile.metadata.name, "backend": self.backend_name,
            "status": self.state.status, "stack": self.state.stack, "components": self.state.components,
            "kubeconfig": self.state.kubeconfig, "capabilities": sorted(c.value for c in self.capabilities),
            "uid": self.state.uid, "kubernetes_version": self.kubernetes_version,
            "component_owners": self.state.component_owners,
        }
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

    def deploy(self, path: str | Path, **kw: Any) -> dict[str, Any]:
        """Build/load/apply a component under development (see kuberep.deploy)."""
        from .deploy import deploy

        rec = deploy(self, Path(path), **kw)
        self.state.deployed = [d for d in self.state.deployed if d.get("name") != rec["name"]] + [rec]
        self.state.save()
        return rec


def _normalize_version(v: str | None) -> str | None:
    """``1.35.5`` -> ``v1.35.5`` (what servers report); image references are kept verbatim."""
    v = (v or "").strip() or None
    return f"v{v}" if v and v[0].isdigit() else v


def _profile_from_state(st: EnvState, catalog: Catalog) -> tuple[Profile, TopologySpec]:
    """Rebuild the profile + topology an environment was created with from its state file."""
    eff = dict(st.effective_profile or {})
    if not eff:  # state written before the env got far enough to record its spec
        prof = catalog.profile(st.profile)
        return prof, catalog.resolve_topology(prof.spec.topology)
    topo = TopologySpec.model_validate(eff.get("topology") or {"pools": []})
    spec = {k: v for k, v in eff.items() if k in ProfileSpec.model_fields and k != "topology"}
    spec["topology"] = {"inline": topo.model_dump(mode="json")}
    spec["kubernetes_version"] = st.kubernetes_version or eff.get("kubernetes_version")
    profile = Profile(metadata=Metadata(name=st.profile), spec=ProfileSpec.model_validate(spec))
    current = catalog.profiles.get(st.profile)
    if current is not None:
        cur = current.spec.model_dump(mode="json", exclude={"topology", "kubernetes_version"})
        if any(cur.get(k) != spec.get(k) for k in cur if k not in ("topology", "kubernetes_version")):
            log.info("catalog profile '%s' changed since environment '%s' was created; using the recorded spec",
                     st.profile, st.name)
    return profile, topo


def _version() -> str:
    try:
        from importlib.metadata import version

        return version("kuberep")
    except Exception:  # noqa: BLE001
        return "unknown"
