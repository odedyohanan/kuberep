"""Profiles declared with ``spec.extends``: resolution, merge rules and errors."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
import yaml
from typer.testing import CliRunner

from kuberep.catalog import Catalog
from kuberep.errors import CatalogError, ConfigError

BASE = "scheduler-large-scale"  # built-in: kwok, large-virtual-fleet with fleet.count 50


@pytest.fixture
def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.delenv("KUBEREP_CATALOG_PATH", raising=False)
    proj = tmp_path / ".kuberep"
    (proj / "profiles").mkdir(parents=True)
    monkeypatch.setenv("KUBEREP_PROJECT_DIR", str(proj))
    return proj


def _profile(proj: Path, name: str, spec: dict[str, Any], **top: Any) -> None:
    doc = {"apiVersion": "kuberep.dev/v1alpha1", "kind": "Profile", "metadata": {"name": name}, "spec": spec, **top}
    (proj / "profiles" / f"{name}.yaml").write_text(yaml.safe_dump(doc))


def test_minimal_child_inherits_everything(project: Path) -> None:
    _profile(project, "mine", {"extends": BASE})
    cat = Catalog.load()
    base, mine = cat.profile(BASE), cat.profile("mine")
    assert mine.spec.extends == BASE
    assert mine.spec.backend == base.spec.backend
    assert mine.spec.topology == base.spec.topology
    assert mine.spec.collectors == base.spec.collectors
    assert mine.spec.resources == base.spec.resources
    assert mine.metadata.description == base.metadata.description
    assert cat.origins["Profile/mine"] == "project"


def test_validation_claims_are_not_inherited(project: Path) -> None:
    _profile(project, "mine", {"extends": BASE})
    cat = Catalog.load()
    assert cat.profile(BASE).spec.platforms_validated  # the parent has evidence
    mine = cat.profile("mine")
    assert mine.spec.platforms_validated == []
    assert mine.spec.validation_evidence is None
    assert mine.status.value == "experimental"


def test_explicit_status_is_kept(project: Path) -> None:
    _profile(project, "mine", {"extends": BASE}, status="planned")
    assert Catalog.load().profile("mine").status.value == "planned"


def test_topology_parameters_merge(project: Path) -> None:
    _profile(project, "mine", {"extends": BASE, "topology": {"parameters": {"fleet.count": 200}}})
    cat = Catalog.load()
    mine = cat.profile("mine")
    assert mine.spec.topology.profile == cat.profile(BASE).spec.topology.profile
    assert mine.spec.topology.parameters["fleet.count"] == 200
    assert cat.resolve_topology(mine.spec.topology).total() == 200


def test_topology_with_profile_replaces(project: Path) -> None:
    _profile(project, "mine", {"extends": BASE, "topology": {"profile": "large-virtual-fleet"}})
    mine = Catalog.load().profile("mine")
    assert mine.spec.topology.parameters == {}


def test_lists_replace_and_add_appends(project: Path) -> None:
    _profile(project, "replace", {"extends": BASE, "collectors": ["kubernetes-events"]})
    _profile(project, "append", {"extends": BASE, "add_collectors": ["kubernetes-events", "node-inventory"],
                                 "add_scenarios": ["trace-replay"]})
    cat = Catalog.load()
    base = cat.profile(BASE)
    assert cat.profile("replace").spec.collectors == ["kubernetes-events"]
    appended = cat.profile("append")
    assert appended.spec.collectors == base.spec.collectors + [
        c for c in ["node-inventory"] if c not in base.spec.collectors]
    assert appended.spec.scenarios == base.spec.scenarios  # trace-replay already present: no duplicate


def test_scalars_and_metadata(project: Path) -> None:
    (project / "profiles" / "mine.yaml").write_text(yaml.safe_dump({
        "apiVersion": "kuberep.dev/v1alpha1", "kind": "Profile",
        "metadata": {"name": "mine", "description": "my fleet"},
        "spec": {"extends": BASE, "kubernetes_version": "v1.35.0", "intended_use": "mine"},
    }))
    mine = Catalog.load().profile("mine")
    assert mine.spec.kubernetes_version == "v1.35.0"
    assert mine.spec.intended_use == "mine"
    assert mine.metadata.name == "mine"
    assert mine.metadata.description == "my fleet"


def test_chain_and_order_independence(project: Path) -> None:
    # "a-child" sorts before "b-parent": resolution must not depend on file order.
    _profile(project, "a-child", {"extends": "b-parent", "add_collectors": ["node-inventory"]})
    _profile(project, "b-parent", {"extends": BASE, "topology": {"parameters": {"fleet.count": 10}}})
    cat = Catalog.load()
    child = cat.profile("a-child")
    assert child.spec.extends == "b-parent"
    assert child.spec.topology.parameters["fleet.count"] == 10
    assert "node-inventory" in child.spec.collectors


def test_cycle_is_an_error(project: Path) -> None:
    _profile(project, "a", {"extends": "b"})
    _profile(project, "b", {"extends": "a"})
    with pytest.raises(CatalogError, match="cycle"):
        Catalog.load()


def test_self_extension_is_an_error(project: Path) -> None:
    _profile(project, BASE, {"extends": BASE})
    with pytest.raises(CatalogError, match="cycle"):
        Catalog.load()


def test_unknown_parent_is_an_error(project: Path) -> None:
    _profile(project, "mine", {"extends": "does-not-exist"})
    with pytest.raises(CatalogError, match="unknown profile 'does-not-exist'"):
        Catalog.load()


def test_unknown_field_in_child_is_an_error(project: Path) -> None:
    _profile(project, "mine", {"extends": BASE, "nodes": 3})
    with pytest.raises(ConfigError, match="nodes"):
        Catalog.load()


def test_bad_add_value_is_an_error(project: Path) -> None:
    _profile(project, "mine", {"extends": BASE, "add_collectors": "node-inventory"})
    with pytest.raises(ConfigError, match="add_collectors"):
        Catalog.load()


def test_later_full_definition_replaces_pending_child(tmp_path: Path, project: Path,
                                                      monkeypatch: pytest.MonkeyPatch) -> None:
    _profile(project, "mine", {"extends": BASE})
    extra = tmp_path / "extra"
    (extra / "profiles").mkdir(parents=True)
    full = Catalog.load().profile(BASE).model_dump(mode="json")
    full["metadata"]["name"] = "mine"
    full["metadata"]["description"] = "full definition"
    (extra / "profiles" / "mine.yaml").write_text(yaml.safe_dump(full))
    mine = Catalog.load(extra_dirs=[extra]).profile("mine")
    assert mine.spec.extends is None
    assert mine.metadata.description == "full definition"


def test_child_passes_cross_validation(project: Path) -> None:
    _profile(project, "mine", {"extends": BASE, "topology": {"parameters": {"fleet.count": 5}}})
    problems = [p for p in Catalog.load().validate_all() if "profile mine" in p]
    assert problems == []


def test_catalog_show_prints_resolved_profile(project: Path) -> None:
    from kuberep.cli import app

    _profile(project, "mine", {"extends": BASE, "topology": {"parameters": {"fleet.count": 7}}})
    res = CliRunner().invoke(app, ["catalog", "show", "mine", "--json"])
    assert res.exit_code == 0, res.output
    data = json.loads(res.output)
    assert data["spec"]["extends"] == BASE
    assert data["spec"]["backend"] == "kwok"
    assert data["origin"] == "project"


def test_topology_change_drops_measured_totals(project: Path) -> None:
    _profile(project, "same", {"extends": BASE})
    _profile(project, "resized", {"extends": BASE, "topology": {"parameters": {"fleet.count": 10}}})
    cat = Catalog.load()
    base = cat.profile(BASE).spec.resources
    assert cat.profile("same").spec.resources == base
    resized = cat.profile("resized").spec.resources
    assert "memory" not in resized and "startup_seconds" not in resized
    assert resized["memory_per_virtual_node"] == base["memory_per_virtual_node"]
