"""Catalog loading and resolution.

The built-in catalog ships as YAML inside the package (``kuberep/catalog/<kind>s/*.yaml``).
Users extend it - without touching KubeREP - by pointing ``KUBEREP_CATALOG_PATH`` (os.pathsep
separated) at directories with the same layout, or by passing ``extra_dirs``. Later entries
override earlier ones with the same name.
"""

from __future__ import annotations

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

BUILTIN = Path(__file__).parent
SUBDIRS = {"Profile": "profiles", "Topology": "topologies", "Component": "components", "Scenario": "scenarios",
           "Trace": "traces"}


def load_yaml(path: Path) -> list[dict[str, Any]]:
    try:
        docs = [d for d in yaml.safe_load_all(path.read_text()) if d]
    except yaml.YAMLError as exc:
        raise ConfigError(f"{path.name}: invalid YAML: {exc}") from exc
    return docs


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

    @classmethod
    def load(cls, extra_dirs: list[Path] | None = None) -> Catalog:
        dirs = [BUILTIN]
        env = os.environ.get("KUBEREP_CATALOG_PATH")
        if env:
            dirs += [Path(p) for p in env.split(os.pathsep) if p]
        dirs += list(extra_dirs or [])
        cat = cls()
        for d in dirs:
            for kind, sub in SUBDIRS.items():
                for f in sorted((d / sub).glob("*.yaml")) if (d / sub).is_dir() else []:
                    for doc in load_yaml(f):
                        obj = parse(doc, f"{sub}/{f.name}", expect=kind)
                        cat._add(obj, f"{sub}/{f.name}")
                        cat.paths[f"{obj.kind}/{obj.metadata.name}"] = str(f)
                        if kind == "Trace":
                            cat.trace_dirs[obj.metadata.name] = f.parent
        return cat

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
        for c in self.components.values():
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
