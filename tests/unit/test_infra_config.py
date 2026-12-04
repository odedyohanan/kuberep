"""Config parsing/validation errors, catalog resolution and overrides, topology parameters."""

from __future__ import annotations

import pytest

from kuberep.catalog import Catalog
from kuberep.config import NodePool, TopologyRef, TopologySpec, apply_topology_parameters, deep_merge, parse
from kuberep.errors import CatalogError, ConfigError

PROFILE = {
    "apiVersion": "kuberep.dev/v1alpha1",
    "kind": "Profile",
    "metadata": {"name": "p"},
    "spec": {"backend": "kwok", "topology": {"profile": "homogeneous-cpu"}},
}


def test_parse_ok() -> None:
    assert parse(PROFILE, expect="Profile").spec.backend == "kwok"


@pytest.mark.parametrize(
    ("mutate", "needle"),
    [
        (lambda d: d["spec"].update(backend="minikube"), "spec.backend"),
        (lambda d: d["spec"].update(bogus=1), "spec.bogus"),
        (lambda d: d["spec"]["topology"].update(parameters="x"), "spec.topology.parameters"),
        (lambda d: d.update(apiVersion="v1"), "unsupported apiVersion"),
        (lambda d: d.update(kind="Nope"), "expected kind 'Profile'"),
        (lambda d: d["metadata"].pop("name"), "metadata.name"),
    ],
)
def test_parse_errors_name_field_paths(mutate, needle: str) -> None:
    import copy

    d = copy.deepcopy(PROFILE)
    mutate(d)
    with pytest.raises(ConfigError) as ei:
        parse(d, "x.yaml", expect="Profile")
    assert needle in str(ei.value)
    assert ei.value.exit_code == 2


def test_parse_non_mapping() -> None:
    with pytest.raises(ConfigError, match="mapping"):
        parse(["a"], "x.yaml")  # type: ignore[arg-type]


def test_pool_validation() -> None:
    with pytest.raises(ValueError, match="DNS label"):
        NodePool(name="Bad_Name")
    with pytest.raises(ValueError):
        NodePool(name="a", count=-1)
    with pytest.raises(ValueError, match="duplicate"):
        TopologySpec(pools=[NodePool(name="a"), NodePool(name="a")])


def test_topology_parameters() -> None:
    spec = TopologySpec(pools=[NodePool(name="cpu", count=2), NodePool(name="gpu", gpus=4)])
    out = apply_topology_parameters(spec, {"cpu": 5, "gpu.gpus": 8, "gpu.zone": "z1"})
    assert out.pools[0].count == 5 and out.pools[1].gpus == 8 and out.pools[1].zone == "z1"
    with pytest.raises(ConfigError, match="unknown pool 'nope'"):
        apply_topology_parameters(spec, {"nope": 1})
    with pytest.raises(ConfigError, match="unknown pool field"):
        apply_topology_parameters(spec, {"cpu.colour": 1})
    with pytest.raises(ConfigError, match="topology parameters"):
        apply_topology_parameters(spec, {"cpu.count": -3})


def test_deep_merge_replaces_lists_and_merges_dicts() -> None:
    base = {"a": {"b": 1, "c": [1, 2]}, "d": 1}
    out = deep_merge(base, {"a": {"c": [3]}, "e": 2})
    assert out == {"a": {"b": 1, "c": [3]}, "d": 1, "e": 2}
    assert base["a"]["c"] == [1, 2]  # input untouched


def test_effective_profile_overrides() -> None:
    cat = Catalog.load()
    p = cat.effective_profile("scheduler-large-scale", {"spec": {"kubernetes_version": "v1.35.8"}})
    assert p.spec.kubernetes_version == "v1.35.8"
    assert p.spec.backend == "kwok"  # untouched fields preserved
    assert cat.effective_profile("scheduler-large-scale") is cat.profile("scheduler-large-scale")
    with pytest.raises(ConfigError, match="spec.backend"):
        cat.effective_profile("scheduler-large-scale", {"spec": {"backend": "nope"}})
    with pytest.raises(CatalogError, match="unknown profile"):
        cat.effective_profile("does-not-exist")


def test_resolve_topology_parameters_and_override() -> None:
    cat = Catalog.load()
    ref = cat.profile("scheduler-large-scale").spec.topology
    assert cat.resolve_topology(ref).total() == 50  # profile parameter fleet.count=50
    assert cat.resolve_topology(ref, TopologyRef(parameters={"fleet.count": 200})).total() == 200
    other = cat.resolve_topology(ref, TopologyRef(profile="multi-zone"))
    assert {p.name for p in other.pools} == {"zone-a", "zone-b", "zone-c"}
    inline = cat.resolve_topology(ref, TopologyRef(inline=TopologySpec(pools=[NodePool(name="x", count=3)])))
    assert inline.total() == 3
    with pytest.raises(ConfigError):
        cat.resolve_topology(TopologyRef())


def test_scheduler_large_scale_profile_is_consistent() -> None:
    cat = Catalog.load()
    problems = [p for p in cat.validate_all() if p.startswith("profile scheduler-large-scale")]
    assert problems == []
    prof = cat.profile("scheduler-large-scale")
    assert prof.spec.backend == "kwok"
    assert set(prof.spec.resources) >= {"memory", "memory_base", "memory_per_virtual_node"}


def test_fixture_catalog_extends_builtin(isolated_home) -> None:
    cat = Catalog.load()
    assert "infra-kind-single" in cat.profiles and "scheduler-large-scale" in cat.profiles


from infra_fixtures import isolated_home  # noqa: E402,F401  (pytest fixture)
