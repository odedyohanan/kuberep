"""Catalog loading and resolution.

The built-in catalog ships as YAML inside the package (``kuberep/catalog/<kind>s/*.yaml``).
Users extend it - without touching KubeREP - by pointing ``KUBEREP_CATALOG_PATH`` (os.pathsep
separated) at directories with the same layout, by keeping a ``.kuberep/`` folder in their project
(found from the working directory upwards, see :func:`find_project_dir`), or by passing
``extra_dirs``. Later entries override earlier ones with the same name.
"""

from __future__ import annotations

import copy
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from ..config import (
    Component,
    Experiment,
    Profile,
    Scenario,
    Topology,
    TopologyRef,
    TopologySpec,
    Trace,
    apply_topology_parameters,
    deep_merge,
    parse,
)
from ..errors import CatalogError, ConfigError
from ..plugins import load_plugin_files, resolve_plugin_files

BUILTIN = Path(__file__).parent
PROJECT_DIRNAME = ".kuberep"
PROJECT_ENV = "KUBEREP_PROJECT_DIR"  # explicit project catalog dir, or "none" to disable discovery
SUBDIRS = {"Profile": "profiles", "Topology": "topologies", "Component": "components", "Scenario": "scenarios",
           "Trace": "traces"}


def load_yaml(path: Path) -> list[dict[str, Any]]:
    try:
        docs = [d for d in yaml.safe_load_all(path.read_text()) if d]
    except yaml.YAMLError as exc:
        raise ConfigError(f"{path.name}: invalid YAML: {exc}") from exc
    return docs


def find_project_dir(start: Path | None = None) -> Path | None:
    """The project's ``.kuberep/`` catalog directory, or None.

    ``KUBEREP_PROJECT_DIR`` wins when set: a directory path, or ``none``/empty to disable discovery.
    Otherwise search from ``start`` (default: the working directory) upwards and stop after the
    repository root (the first directory holding ``.git``). The home directory and everything above
    it are never searched, and KubeREP's own state directory (``KUBEREP_HOME``, default
    ``~/.kuberep``) is never taken for a project folder.
    """
    from ..state import home as kuberep_home

    env = os.environ.get(PROJECT_ENV)
    if env is not None:
        if env.strip().lower() in ("", "none"):
            return None
        d = Path(env).expanduser()
        if not d.is_dir():
            raise ConfigError(f"{PROJECT_ENV} is not a directory: {d}",
                              hint=f"unset {PROJECT_ENV} or set it to 'none'")
        return d
    home = Path.home().resolve()
    state = kuberep_home().resolve()
    cur = (start or Path.cwd()).resolve()
    for d in (cur, *cur.parents):
        if d == home or d in home.parents:
            return None
        cand = d / PROJECT_DIRNAME
        if cand.is_dir() and cand.resolve() != state:
            return cand
        if (d / ".git").exists():
            return None
    return None


# Profile fields a child does not inherit: a changed profile is not validated by its parent's evidence.
NOT_INHERITED = ("platforms_validated", "validation_evidence")
# spec.resources keys measured for one topology: dropped when a child changes the topology.
TOPOLOGY_MEASURED = ("memory", "cpus", "startup_seconds")
# ``add_<field>`` in a child's spec appends to the parent's list instead of replacing it.
APPENDABLE = ("components", "optional_components", "collectors", "scenarios", "supported_stacks")


def merge_profile(parent: dict[str, Any], child: dict[str, Any], source: str = "<profile>") -> dict[str, Any]:
    """Merge a declared child profile (raw YAML mapping with ``spec.extends``) onto its resolved parent.

    Rules (documented in docs/extending.md):

    - mappings merge recursively (``resources``, ``topology.parameters``); scalars and lists replace;
    - a child ``topology`` that names ``profile`` or ``inline`` replaces the parent's topology;
      one that only has ``parameters`` merges them into the parent's;
    - ``add_<list>`` appends to the parent's list (duplicates dropped), for: ``components``,
      ``optional_components``, ``collectors``, ``scenarios``, ``supported_stacks``;
    - ``metadata`` merges (the child's name is used); ``status`` is the child's, default experimental;
    - a child that changes ``topology`` drops the parent's measured ``resources`` totals
      (``memory``, ``cpus``, ``startup_seconds``) and keeps the per-node model keys;
    - ``plugins`` is added to the parent's (a parent's plugins may provide what it references);
    - ``platforms_validated`` and ``validation_evidence`` are not inherited.
    """
    cspec = copy.deepcopy(child.get("spec") or {})
    if not isinstance(cspec, dict):
        raise ConfigError(f"{source}: spec must be a mapping")
    parent_name = cspec.pop("extends")
    adds: dict[str, list[Any]] = {}
    for field_name in APPENDABLE:
        value = cspec.pop(f"add_{field_name}", None)
        if value is None:
            continue
        if not isinstance(value, list) or not all(isinstance(x, str) for x in value):
            raise ConfigError(f"{source}: spec.add_{field_name} must be a list of names")
        adds[field_name] = value
    child_plugins = cspec.pop("plugins", None) or []
    if not isinstance(child_plugins, list):
        raise ConfigError(f"{source}: spec.plugins must be a list of file names")
    adds["plugins"] = child_plugins
    ctopo = cspec.pop("topology", None)
    pspec = copy.deepcopy(parent["spec"])
    for field_name in NOT_INHERITED:
        pspec.pop(field_name, None)
    if ctopo is not None and "resources" in pspec and "resources" not in cspec:
        # Measured totals describe the parent's default topology; the per-node model keys still apply.
        pspec["resources"] = {k: v for k, v in pspec["resources"].items() if k not in TOPOLOGY_MEASURED}
    spec = deep_merge(pspec, cspec)
    if ctopo is not None:
        if not isinstance(ctopo, dict):
            raise ConfigError(f"{source}: spec.topology must be a mapping")
        if ctopo.get("profile") or ctopo.get("inline"):
            spec["topology"] = ctopo
        else:
            spec["topology"] = deep_merge(spec.get("topology") or {}, ctopo)
    for field_name, extra in adds.items():
        base = list(spec.get(field_name) or [])
        spec[field_name] = base + [x for x in extra if x not in base]
    spec["extends"] = parent_name
    out = {k: copy.deepcopy(v) for k, v in child.items() if k not in ("metadata", "spec", "status")}
    out["metadata"] = deep_merge(parent.get("metadata") or {}, child.get("metadata") or {})
    out["status"] = child.get("status", "experimental")
    out["spec"] = spec
    return out


def _extends_of(doc: dict[str, Any]) -> str | None:
    spec = doc.get("spec")
    if isinstance(spec, dict) and spec.get("extends") is not None:
        parent = spec["extends"]
        if not isinstance(parent, str) or not parent:
            raise ConfigError("spec.extends must be a profile name")
        return parent
    return None


# Profiles folded into another one; asking for them names the replacement instead of "unknown".
MERGED_PROFILES = {"controller-dev": "operator-dev"}


@dataclass
class Catalog:
    profiles: dict[str, Profile] = field(default_factory=dict)
    topologies: dict[str, Topology] = field(default_factory=dict)
    components: dict[str, Component] = field(default_factory=dict)
    scenarios: dict[str, Scenario] = field(default_factory=dict)
    traces: dict[str, Trace] = field(default_factory=dict)
    trace_dirs: dict[str, Path] = field(default_factory=dict)  # trace name -> dir of its YAML (bundled files)
    sources: dict[str, str] = field(default_factory=dict)  # "Kind/name" -> relative file (for display)
    paths: dict[str, str] = field(default_factory=dict)  # "Kind/name" -> absolute path (checksums only)
    origins: dict[str, str] = field(default_factory=dict)  # "Kind/name" -> builtin|path|project|extra
    plugin_files: dict[str, list[Path]] = field(default_factory=dict)  # profile name -> files (not imported)
    project_dir: Path | None = None

    @classmethod
    def load(cls, extra_dirs: list[Path] | None = None, project: bool = True) -> Catalog:
        """Built-in catalog, then ``KUBEREP_CATALOG_PATH``, then the project's ``.kuberep/``, then
        ``extra_dirs``. ``project=False`` skips project discovery."""
        dirs: list[tuple[Path, str]] = [(BUILTIN, "builtin")]
        env = os.environ.get("KUBEREP_CATALOG_PATH")
        if env:
            dirs += [(Path(p), "path") for p in env.split(os.pathsep) if p]
        cat = cls()
        if project:
            cat.project_dir = find_project_dir()
            if cat.project_dir is not None:
                dirs.append((cat.project_dir, "project"))
        dirs += [(Path(d), "extra") for d in extra_dirs or []]
        # Profiles declared with spec.extends are resolved after every directory is read, so a
        # project profile can extend a built-in one (or one from a later directory).
        pending: dict[str, tuple[dict[str, Any], str, Path, str]] = {}
        for d, origin in dirs:
            for kind, sub in SUBDIRS.items():
                for f in sorted((d / sub).glob("*.yaml")) if (d / sub).is_dir() else []:
                    for doc in load_yaml(f):
                        src = f"{sub}/{f.name}"
                        if kind == "Profile" and isinstance(doc, dict):
                            try:
                                parent = _extends_of(doc)
                            except ConfigError as exc:
                                raise ConfigError(f"{src}: {exc.args[0]}") from exc
                            if parent is not None:
                                name = (doc.get("metadata") or {}).get("name")
                                if not isinstance(name, str) or not name:
                                    raise ConfigError(f"{src}: metadata.name is required")
                                if doc.get("kind") != "Profile":
                                    parse(doc, src, expect=kind)  # raises the usual kind error
                                cat.profiles.pop(name, None)
                                pending[name] = (doc, src, f, origin)
                                continue
                        obj = parse(doc, src, expect=kind)
                        if kind == "Profile":
                            pending.pop(obj.metadata.name, None)
                        cat._record(obj, src, f, origin)
                        if kind == "Trace":
                            cat.trace_dirs[obj.metadata.name] = f.parent
        cat._resolve_extends(pending)
        return cat

    def _record(self, obj: Any, src: str, path: Path, origin: str,
                plugin_files: list[Path] | None = None) -> None:
        self._add(obj, src)
        self.paths[f"{obj.kind}/{obj.metadata.name}"] = str(path)
        self.origins[f"{obj.kind}/{obj.metadata.name}"] = origin
        if obj.kind == "Profile":
            if plugin_files is None:
                plugin_files = resolve_plugin_files(path.parent.parent, obj.spec.plugins, src)
            if plugin_files:
                self.plugin_files[obj.metadata.name] = plugin_files
            else:
                self.plugin_files.pop(obj.metadata.name, None)

    def load_profile_plugins(self, name: str) -> list[Path]:
        """Import the plugin files profile ``name`` lists (and inherits). Returns the files."""
        files = self.plugin_files.get(name, [])
        load_plugin_files(files)
        return files

    def _resolve_extends(self, pending: dict[str, tuple[dict[str, Any], str, Path, str]]) -> None:
        def resolve(name: str, chain: list[str]) -> Profile:
            if name in self.profiles:
                return self.profiles[name]
            if name not in pending:
                raise CatalogError(
                    f"profile '{chain[-1]}' extends unknown profile '{name}'",
                    hint=f"available: {', '.join(sorted(set(self.profiles) | set(pending)))}",
                )
            if name in chain:
                raise CatalogError(f"profile extends cycle: {' -> '.join([*chain, name])}")
            doc, src, path, origin = pending[name]
            parent_name = doc["spec"]["extends"]
            parent = resolve(parent_name, [*chain, name])
            merged = merge_profile(parent.model_dump(mode="json"), doc, src)
            obj = parse(merged, f"{src} (extends {parent_name})", expect="Profile")
            own = resolve_plugin_files(path.parent.parent, list(doc["spec"].get("plugins") or []), src)
            inherited = self.plugin_files.get(parent_name, [])
            self._record(obj, src, path, origin, inherited + [f for f in own if f not in inherited])
            return obj

        for name in list(pending):
            resolve(name, [])

    def _add(self, obj: Any, src: str) -> None:
        table = {
            "Profile": self.profiles,
            "Topology": self.topologies,
            "Component": self.components,
            "Scenario": self.scenarios,
            "Trace": self.traces,
        }[obj.kind]
        table[obj.metadata.name] = obj
        self.sources[f"{obj.kind}/{obj.metadata.name}"] = src

    # ----------------------------------------------------------- lookups

    def _get(self, table: dict[str, Any], kind: str, name: str) -> Any:
        if name not in table and kind == "profile" and name in MERGED_PROFILES:
            raise CatalogError(f"profile '{name}' was merged into '{MERGED_PROFILES[name]}'",
                               hint=f"use `kuberep up {MERGED_PROFILES[name]}`: same cluster, same scenarios")
        if name not in table:
            raise CatalogError(
                f"unknown {kind} '{name}'", hint=f"available: {', '.join(sorted(table)) or '(none)'}"
            )
        return table[name]

    def profile(self, name: str) -> Profile:
        return self._get(self.profiles, "profile", name)

    def topology(self, name: str) -> Topology:
        return self._get(self.topologies, "topology", name)

    def component(self, name: str) -> Component:
        return self._get(self.components, "component", name)

    def scenario(self, name: str) -> Scenario:
        return self._get(self.scenarios, "scenario", name)

    def trace(self, name: str) -> Trace:
        return self._get(self.traces, "trace", name)

    # ----------------------------------------------------------- resolution

    def resolve_topology(self, ref: TopologyRef, override: TopologyRef | None = None) -> TopologySpec:
        base_ref = ref
        if override is not None and (override.profile or override.inline):
            base_ref = override
        if base_ref.inline is not None:
            spec = base_ref.inline
        elif base_ref.profile:
            spec = self.topology(base_ref.profile).spec
        else:
            raise ConfigError("topology must reference a catalog topology (profile:) or define inline:")
        params = dict(base_ref.parameters)
        if override is not None and base_ref is ref:
            params.update(override.parameters)
        elif override is not None:
            params = dict(override.parameters)
        return apply_topology_parameters(spec, params) if params else spec

    def effective_profile(self, name: str, overrides: dict[str, Any] | None = None) -> Profile:
        """Profile with user overrides deep-merged (no need to copy the whole profile)."""
        prof = self.profile(name)
        if not overrides:
            return prof
        merged = deep_merge(prof.model_dump(mode="json"), overrides)
        return parse(merged, f"profile '{name}' with overrides", expect="Profile")

    def validate_all(self) -> list[str]:
        """Cross-reference validation. Returns a list of problems (empty = OK)."""
        from ..backends import backend_capabilities
        from ..scenarios import RUNNERS
        from ..scheduling import load_plugins

        load_plugins()
        problems: list[str] = []
        for name in sorted(self.plugin_files):
            try:
                self.load_profile_plugins(name)
            except ConfigError as exc:
                problems.append(f"profile {name}: {exc.args[0]}")
        for sc in self.scenarios.values():
            if sc.spec.type not in RUNNERS:
                problems.append(f"scenario {sc.metadata.name}: no runner for type '{sc.spec.type}' "
                                f"(available: {', '.join(sorted(RUNNERS))})")
        for p in self.profiles.values():
            n = p.metadata.name
            try:
                topo = self.resolve_topology(p.spec.topology)
            except ConfigError as exc:
                problems.append(f"profile {n}: {exc}")
                continue
            caps = backend_capabilities(p.spec.backend, topo)
            for c in p.spec.components + p.spec.optional_components:
                if c not in self.components:
                    problems.append(f"profile {n}: unknown component '{c}'")
                    continue
                missing = set(self.components[c].spec.requires_capabilities) - caps
                if missing:
                    problems.append(
                        f"profile {n}: component '{c}' needs {sorted(m.value for m in missing)}"
                    )
            for s in p.spec.scenarios:
                if s not in self.scenarios:
                    problems.append(f"profile {n}: unknown scenario '{s}'")
                    continue
                missing = set(self.scenarios[s].spec.requires_capabilities) - caps
                if missing:
                    problems.append(
                        f"profile {n}: scenario '{s}' needs {sorted(m.value for m in missing)}"
                    )
            from ..scheduling import STACKS

            for st in p.spec.supported_stacks + ([p.spec.scheduling_stack] if p.spec.scheduling_stack else []):
                if st not in STACKS:
                    problems.append(f"profile {n}: unknown scheduling stack '{st}'")
            from ..observe.collectors import validate_collectors

            for col in validate_collectors(p.spec.collectors or []):
                problems.append(f"profile {n}: unknown collector '{col}'")
            if p.spec.backend == "kind" and topo.virtual_pools:
                problems.append(f"profile {n}: backend 'kind' cannot host virtual pools (use 'hybrid')")
            if p.spec.backend == "kwok" and topo.real_pools:
                problems.append(f"profile {n}: backend 'kwok' cannot host real pools (use 'hybrid')")
        from ..components.external import HANDLERS

        for c in self.components.values():
            inst = c.spec.install
            if inst.type == "external" and inst.handler not in HANDLERS:
                problems.append(f"component {c.metadata.name}: unknown external handler '{inst.handler}' "
                                f"(available: {', '.join(sorted(HANDLERS))})")
            for dep in c.spec.depends_on + c.spec.conflicts:
                if dep not in self.components:
                    problems.append(f"component {c.metadata.name}: unknown reference '{dep}'")
        from ..traces import validate_traces

        problems += validate_traces(self)
        return problems


def load_experiment(path: str | Path) -> Experiment:
    p = Path(path)
    if not p.exists():
        raise ConfigError(f"experiment file not found: {p}")
    docs = load_yaml(p)
    if len(docs) != 1:
        raise ConfigError(f"{p.name}: expected exactly one YAML document")
    return parse(docs[0], p.name, expect="Experiment")
