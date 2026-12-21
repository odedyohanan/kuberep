"""Unit tests for ReconciliationTest parsing, suites and expectation matching (no cluster)."""

from __future__ import annotations

import pytest

from kuberep.catalog import Catalog
from kuberep.errors import CatalogError, ConfigError
from kuberep.scenarios import RUNNERS
from kuberep.scenarios.reconciliation import MISSING, _lines_since, get_path, match, parse_definition

BASE = {
    "resource": {"apiVersion": "demo.kuberep.dev/v1alpha1", "kind": "Greeting", "metadata": {"name": "hello"},
                 "spec": {"name": "World"}},
    "dependents": {"cm": {"apiVersion": "v1", "kind": "ConfigMap", "name": "greeting-hello"}},
    "steps": [
        {"name": "create", "action": "create", "expect": [{"target": "cm", "fields": {"data.message": "x"}}]},
        {"name": "heal", "action": "delete-dependent", "target": "cm", "expect": [{"target": "cm"}]},
        {"name": "delete", "action": "delete", "expect": [{"exists": False}]},
    ],
}


def defn(**over):  # noqa: ANN003, ANN201
    return parse_definition({**BASE, **over})


def test_runner_registered_and_catalog_scenarios_use_it() -> None:
    assert "reconciliation" in RUNNERS
    cat = Catalog.load()
    for name in ("controller-reconciliation", "controller-restart-recovery"):
        sc = cat.scenario(name)
        assert sc.spec.type == "reconciliation"
        assert "real-containers" in {c.value for c in sc.spec.requires_capabilities}
    p = cat.profile("operator-dev")
    assert p.spec.backend == "kind"
    assert p.spec.topology.profile == "single-node-dev"
    with pytest.raises(CatalogError, match="merged into 'operator-dev'"):
        cat.profile("controller-dev")


def test_parse_and_default_suite_is_all_steps() -> None:
    d = defn()
    assert [s.name for s in d.suite("default")] == ["create", "heal", "delete"]
    assert [s.name for s in d.suite(None)] == ["create", "heal", "delete"]


def test_named_suite_selects_and_orders_steps() -> None:
    d = defn(suites={"quick": ["delete", "create"]})
    assert [s.name for s in d.suite("quick")] == ["delete", "create"]
    with pytest.raises(ConfigError, match="unknown suite"):
        d.suite("nope")


@pytest.mark.parametrize("bad,msg", [
    ({"steps": [{"name": "a", "action": "patch"}]}, "needs `patch`"),
    ({"steps": [{"name": "a", "action": "delete-dependent", "target": "nope"}]}, "target must be one of"),
    ({"steps": [{"name": "a", "action": "create", "expect": [{"target": "zz"}]}]}, "unknown expectation target"),
    ({"steps": [{"name": "a", "action": "create"}, {"name": "a", "action": "delete"}]}, "duplicate step"),
    ({"steps": [{"name": "a", "action": "explode"}]}, "action"),
    ({"steps": [{"name": "a", "action": "wait"}]}, "wait step needs"),
    ({"suites": {"s": ["missing"]}}, "unknown steps"),
    ({"resource": {"kind": "Greeting"}}, "apiVersion, kind and metadata.name"),
])
def test_invalid_definitions_rejected(bad: dict, msg: str) -> None:
    with pytest.raises(ConfigError, match=msg):
        defn(**bad)


def test_example_definition_parses() -> None:
    from pathlib import Path

    from kuberep.scenarios.reconciliation import load_definition

    d = load_definition(Path(__file__).resolve().parents[2] / "examples/operator/test/reconciliation.yaml")
    assert "invalid-spec" in [s.name for s in d.suite("default")]
    assert any(s.failure for s in d.steps)
    assert [s.action for s in d.suite("restart-recovery")].count("start-controller") == 1


def test_get_path() -> None:
    obj = {"status": {"ready": True, "conditions": [{"type": "Ready"}]}}
    assert get_path(obj, "status.ready") is True
    assert get_path(obj, "status.conditions.0.type") == "Ready"
    assert get_path(obj, "status.nope") is MISSING
    assert get_path(obj, "status.conditions.5") is MISSING


@pytest.mark.parametrize("actual,expected,gen,ok", [
    ("Hello, World!", "Hello, World!", None, True),
    ("3", 3, None, True),                      # ConfigMap string vs YAML int
    (True, True, None, True),
    ("true", True, None, True),
    (2, "$generation", 2, True),
    ("2", "$generation", 3, False),
    (MISSING, {"$exists": False}, None, True),
    (None, {"$exists": False}, None, True),
    ("x", {"$exists": True}, None, True),
    ("invalid spec.name 'R2'", {"$contains": "invalid"}, None, True),
    (MISSING, {"$contains": "x"}, None, False),
    ("a", {"$ne": "b"}, None, True),
    (MISSING, {"$ne": "b"}, None, True),
    ("abc-123", {"$regex": r"\d+$"}, None, True),
    (MISSING, "x", None, False),
])
def test_match(actual, expected, gen, ok) -> None:  # noqa: ANN001
    assert match(actual, expected, gen) is ok


def test_unknown_matcher_is_config_error() -> None:
    with pytest.raises(ConfigError, match="unknown matcher"):
        match("x", {"$gt": 1}, None)


def test_lines_since_filters_by_timestamp() -> None:
    text = ("2026-12-04T10:00:00.100000000Z early\n"
            "2026-12-04T10:00:05.000000001Z reconcile a/b result=ok\n"
            "garbage line\n")
    from datetime import UTC, datetime

    since = datetime(2026, 12, 4, 10, 0, 1, tzinfo=UTC).timestamp()
    assert _lines_since(text, since) == ["reconcile a/b result=ok"]


def test_resolve_component_rules() -> None:
    from types import SimpleNamespace

    from kuberep.scenarios.reconciliation import ReconciliationRunner

    a = {"name": "a", "test": {"definition": "x"}}
    b = {"name": "b"}
    ctx = SimpleNamespace(params={}, deployed=[a])
    assert ReconciliationRunner.resolve_component(ctx)["name"] == "a"
    ctx = SimpleNamespace(params={}, deployed=[a, b])
    assert ReconciliationRunner.resolve_component(ctx)["name"] == "a"  # only one is testable
    ctx = SimpleNamespace(params={"component": "c"}, deployed=[a, b])
    with pytest.raises(ConfigError, match="not deployed"):
        ReconciliationRunner.resolve_component(ctx)
    ctx = SimpleNamespace(params={}, deployed=[])
    assert ReconciliationRunner.resolve_component(ctx) is None
    with pytest.raises(ConfigError, match="no reconciliation test definition"):
        ReconciliationRunner.resolve_definition(ctx, None)
