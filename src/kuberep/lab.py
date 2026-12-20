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
import functools
import logging
import re
import time
import uuid
from pathlib import Path
from typing import Any

from . import components as comp_mod
from . import tools
from .backends import BACKENDS, Backend, backend_capabilities
from .catalog import Catalog
from .components import external
from .config import Capability, Component, Experiment, Metadata, Profile, ProfileSpec, TopologyRef, TopologySpec
from .errors import CapabilityError, ComponentError, ConfigError, KubeREPError, SafetyError
from .kube import Kube
from .plugins import load_plugin_files
from .results import ExperimentResult
from .safety import EXPERIMENT_SELECTOR, WORKLOAD_NAMESPACE, assert_local_cluster
from .scheduling import get_stack
from .state import CLUSTER_PREFIX, EnvState, envs_dir, set_current, validate_env_name

log = logging.getLogger("kuberep.lab")



def _locked(what: str):
    """Hold the environment lock (see execution.env_lock) for the duration of a Lab method."""
    def wrap(fn):
        @functools.wraps(fn)
        def inner(self, *a, **k):
            from .execution import env_lock

            with env_lock(self, what):
                return fn(self, *a, **k)
        return inner
    return wrap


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
        if overrides and "plugins" in (overrides.get("spec") or {}):
            raise ConfigError("plugins cannot be overridden", hint="list them in the profile's spec.plugins")
        prof: Profile = self.catalog.effective_profile(profile, overrides)
        plugin_files = self.catalog.load_profile_plugins(profile)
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
        if version and not (re.fullmatch(r"v\d+\.\d+(\.\d+)?", version) or "/" in version or ":" in version):
            raise ConfigError(f"invalid Kubernetes version '{version}'",
                              hint="e.g. v1.36.4 (or a full kind node image reference)")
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
            plugin_files=[str(f) for f in plugin_files],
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
        if st.plugin_files:
            try:
                load_plugin_files(st.plugin_files)
            except KubeREPError as exc:
                log.warning("project plugins not loadable (%s); lifecycle commands still work", exc)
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
                self._external_each("uninstall")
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

    @_locked("destroying it")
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
                if not getattr(self, "_uid_checked", False):
                    self._verify_offline_ownership()
            self._external_each("uninstall")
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
        for d in list(self.state.deployed):  # K-CODE-10: state.json is the only record of deployments
            try:
                self.undeploy(d["name"])
            except Exception as exc:  # noqa: BLE001
                log.warning("could not undeploy %s from the existing cluster: %s", d.get("name"), exc)
        for c in reversed(list(self.state.components)):
            if self.state.component_owners.get(c) == "kuberep":
                try:
                    self.remove_component(c)
                except Exception as exc:  # noqa: BLE001
                    log.warning("could not remove component %s: %s", c, exc)

    def _verify_offline_ownership(self) -> None:
        """Ownership check when the API (and its uid marker) is unreachable, e.g. a stopped cluster (J-SEC-04).

        The cluster's containers must have been created after this environment's state and within an
        hour of it; a same-named cluster from another KUBEREP_HOME was created at a different time.
        """
        from datetime import datetime

        names = self.backend.containers() if hasattr(self.backend, "containers") else []
        for n in names:
            proc = tools.run(["docker", "inspect", "-f", "{{.Created}}", n], check=False, quiet=True, timeout=30)
            if proc.returncode != 0:
                continue
            created = datetime.fromisoformat(proc.stdout.strip()[:26].rstrip("Z") + "+00:00").timestamp()
            if not (self.state.created_at - 120 <= created <= self.state.created_at + 3600):
                raise SafetyError(
                    f"cannot verify that cluster {self.state.cluster_name} belongs to environment '{self.name}': its "
                    "API is unreachable and its containers were not created by this environment",
                    hint="start it (`kuberep start`) so the ownership marker can be checked, or remove it yourself",
                )

    def stop(self) -> None:
        if self.backend_name != "existing":
            self._verify_uid(Kube(self.state.kubeconfig))  # tolerates an unreachable API
        self._external_each("stop")
        self.backend.stop()
        self.state.status = "stopped"
        self.state.save()

    def start(self) -> None:
        self.backend.start()
        self._kube = None
        self.backend.wait_ready(timeout=300)
        self._verify_uid(Kube(self.state.kubeconfig), required=self.backend_name != "existing")
        self._external_each("start")
        self.state.status = "ready"
        self.state.save()

    def __enter__(self) -> Lab:
        return self.up()

    def __exit__(self, *exc: Any) -> None:
        if not self.persistent and self._created:
            self.down()
        elif self.persistent:
            log.info("keeping persistent environment '%s' (destroy it with `kuberep down -e %s`)", self.name, self.name)
        else:
            log.warning("leaving environment '%s' in place: it existed before this Lab (destroy it with "
                        "`kuberep down -e %s`)", self.name, self.name)

    # ------------------------------------------------------------------ components

    def _owns_component(self, name: str) -> bool:
        owner = self.state.component_owners.get(name)
        if owner is not None:
            return owner == "kuberep"
        # Components recorded before ownership tracking: in a KubeREP-created cluster they are ours.
        return self.backend_name != "existing" and name in self.state.components

    @_locked("installing components")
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
        rep = self._install_external(comp) if external.is_external(comp) else comp_mod.install(self.kube, comp)
        self._record_component(name, "kuberep")
        log.info("component %s %s ready (%s)", name, comp.spec.version, rep.functional)
        return rep

    def _install_external(self, comp: Component) -> comp_mod.ComponentReport:
        handler = external.handler_for(comp)
        rep = comp_mod.ComponentReport(comp.metadata.name, comp.spec.version)
        t0 = time.monotonic()
        try:
            self.state.endpoints[comp.metadata.name] = handler.install(self, comp)
            rep.install_seconds = round(time.monotonic() - t0, 2)
            rep.functional = handler.check(self, comp, functional=True)
        except BaseException:
            with contextlib.suppress(Exception):
                handler.uninstall(self, comp)
            self.state.endpoints.pop(comp.metadata.name, None)
            raise
        return rep

    def _external_components(self) -> list[Component]:
        out = []
        for name in self.state.components:
            comp = self.catalog.components.get(name)
            if comp is not None and external.is_external(comp):
                out.append(comp)
        return out

    def _external_each(self, action: str) -> None:
        """Run stop/start/uninstall on every external component; failures are logged, never fatal."""
        for comp in reversed(self._external_components()):
            try:
                getattr(external.handler_for(comp), action)(self, comp)
            except Exception as exc:  # noqa: BLE001
                log.warning("%s of external component %s failed: %s", action, comp.metadata.name, exc)

    def _record_component(self, name: str, owner: str) -> None:
        if name not in self.state.components:
            self.state.components.append(name)
        self.state.component_owners[name] = owner
        self.state.save()

    @_locked("removing components")
    def remove_component(self, name: str) -> None:
        if name in self.state.components and not self._owns_component(name):
            raise SafetyError(f"component '{name}' was not installed by KubeREP; refusing to remove it")
        comp = self.catalog.component(name)
        if external.is_external(comp):
            external.handler_for(comp).uninstall(self, comp)
            self.state.endpoints.pop(name, None)
        else:
            comp_mod.uninstall(self.kube, comp, foreign_cluster=self.backend_name == "existing")
        if name in self.state.components:
            self.state.components.remove(name)
        self.state.component_owners.pop(name, None)
        self.state.save()

    # ------------------------------------------------------------------ scheduling stacks

    @_locked("switching stacks")
    def use_scheduling_stack(self, name: str, strategy: str = "in-place") -> None:
        """Switch scheduling stack.

        in-place: reset experiment state, uninstall components of the previous stack that the
                  new one does not use, install + functionally verify the new stack's components.
        recreate: destroy and re-create the whole environment from the same persisted environment
                  spec (profile incl. overrides, topology, Kubernetes version) first (strongest
                  isolation; slower). Refused for 'existing' clusters and when components were
                  deployed with ``deploy()`` (they could not be restored).
        """
        self.check_stack(name)
        stack = get_stack(name)
        for c in stack.COMPONENTS:
            comp_mod.check_capabilities(self.catalog.component(c), self.capabilities)
        if strategy == "recreate":
            self._recreate()
        elif strategy != "in-place":
            raise ConfigError("switch strategy must be 'in-place' or 'recreate'")
        from .scheduling.checks import pods_admissible, verify_removed

        check: dict[str, Any] = {"from": self.state.stack, "to": name, "strategy": strategy, "removed": [],
                                 "leftovers": [], "clean": True, "fallback": None}
        self.reset()
        if self.state.stack and self.state.stack != name:
            old = get_stack(self.state.stack)
            # K-CODE-11: until the switch completes no stack is active, so a failed switch never leaves
            # state naming a stack whose components are already gone (runs then re-select explicitly).
            self.state.stack = None
            self.state.save()
            removed = []
            for c in reversed(old.COMPONENTS):
                if (c not in stack.COMPONENTS and c not in self.profile.spec.components
                        and c in self.state.components and self._owns_component(c)):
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
                self.install_component(c, adopt_preexisting=True)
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

    @_locked("resetting")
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
        kube.kubectl("delete", "priorityclass", "-l", EXPERIMENT_SELECTOR, "--ignore-not-found", check=False)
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
            "uid": self.state.uid, "kubernetes_version": self.kubernetes_version,
            "component_owners": self.state.component_owners,
        }
        if self.state.endpoints:
            info["endpoints"] = self.state.endpoints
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

    def verify(self, *, quick: bool = False) -> dict[str, Any]:
        """Check the environment is usable now (see kuberep.verify). Never raises for a failed check.

        Returns ``{"ok", "passed", "failed", "skipped", "checks": [{name, ok, detail, fix, skipped}]}``.
        """
        from .verify import run_checks, summary

        return summary(run_checks(self, quick=quick))

    def diagnostics(self, out: str | Path) -> list[str]:
        # include deployed components' namespaces so controller logs are in the bundle
        namespaces = [WORKLOAD_NAMESPACE] + [d["namespace"] for d in self.state.deployed if d.get("namespace")]
        return self.kube.dump_diagnostics(Path(out), namespaces=list(dict.fromkeys(namespaces)))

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
                declared = self.catalog.scenario(s).spec.parameters if s in self.catalog.scenarios else {}
                params = {**({"component": d["name"]} if "component" in declared else {}), **(parameters or {})}
                try:
                    results.append(self.run(s, parameters=params, name=f"{s}-{d['name']}"))
                except KubeREPError as exc:  # K-CODE-15: one bad scenario must not discard the others
                    now_ = time.time()
                    results.append(ExperimentResult(id=f"{s}-{d['name']}-not-started", name=f"{s}-{d['name']}",
                                                    scenario=s, profile=self.profile.metadata.name,
                                                    stack=self.state.stack, status="failed", started=now_,
                                                    ended=now_, error=str(exc)))
        return results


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
