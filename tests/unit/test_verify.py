"""``kuberep verify``: check results, fixes and exit codes, against a fake cluster."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from typer.testing import CliRunner

from kuberep import components as comp_mod
from kuberep.catalog import Catalog
from kuberep.config import TopologySpec
from kuberep.verify import run_checks, summary


def _node(name: str, ready: bool = True) -> Any:
    cond = SimpleNamespace(type="Ready", status="True" if ready else "False")
    return SimpleNamespace(metadata=SimpleNamespace(name=name), status=SimpleNamespace(conditions=[cond]))


class FakeKube:
    def __init__(self, nodes: list[Any] | None = None, *, down: bool = False, missing: set[str] | None = None) -> None:
        self._nodes = nodes if nodes is not None else [_node("n1"), _node("n2")]
        self.down = down
        self.missing = missing or set()

    def server_version(self) -> str:
        if self.down:
            raise ConnectionError("connection refused\nmore")
        return "v1.36.1"

    def nodes(self) -> list[Any]:
        return self._nodes

    def crd_exists(self, name: str) -> bool:
        return name not in self.missing

    def deployment_ready(self, ns: str, name: str) -> bool:
        return name not in self.missing

    def service_has_endpoints(self, ns: str, name: str) -> bool:
        return name not in self.missing


def _lab(kube: FakeKube, *, status: str = "ready", components: list[str] | None = None, pools: int = 2) -> Any:
    topo = TopologySpec.model_validate(
        {"pools": [{"name": "fleet", "kind": "virtual", "count": pools, "cpu": "4", "memory": "8Gi"}]})
    return SimpleNamespace(
        name="t", backend_name="kwok", kube=kube, topology=topo,
        catalog=Catalog.load(project=False),
        profile=SimpleNamespace(metadata=SimpleNamespace(name="scheduler-large-scale")),
        state=SimpleNamespace(status=status, components=components or []),
    )


def _by_name(checks: list[Any]) -> dict[str, Any]:
    return {c.name: c for c in checks}


def test_all_pass() -> None:
    checks = run_checks(_lab(FakeKube()))
    assert [c.line() for c in checks] == ["PASS state: ready", "PASS api: v1.36.1", "PASS nodes: 2 Ready"]
    assert summary(checks)["ok"] is True


def test_stopped_env_suggests_start() -> None:
    checks = run_checks(_lab(FakeKube(), status="stopped"))
    assert len(checks) == 1
    assert checks[0].line() == "FAIL state: environment is 'stopped'; fix: kuberep start -e t"
    assert summary(checks)["ok"] is False


def test_api_down_skips_the_rest() -> None:
    checks = run_checks(_lab(FakeKube(down=True), components=["kueue"]))
    by = _by_name(checks)
    assert not by["api"].ok and "connection refused" in by["api"].detail and "more" not in by["api"].detail
    assert by["api"].fix == "kuberep start -e t"
    assert by["nodes"].skipped and by["component:kueue"].skipped
    s = summary(checks)
    assert s["ok"] is False and s["failed"] == 1 and s["skipped"] == 2


def test_not_ready_and_missing_nodes() -> None:
    checks = run_checks(_lab(FakeKube([_node("n1"), _node("n2", ready=False)]), pools=3))
    nodes = _by_name(checks)["nodes"]
    assert nodes.line() == "FAIL nodes: 1/3 Ready (not ready: n2); fix: kuberep diagnostics -e t"


def test_component_readiness_failure_names_what_is_missing() -> None:
    checks = run_checks(_lab(FakeKube(missing={"kueue-controller-manager"}), components=["kueue"]), quick=True)
    comp = _by_name(checks)["component:kueue"]
    assert not comp.ok
    assert "deployment kueue-system/kueue-controller-manager not available" in comp.detail
    assert comp.fix == "kuberep diagnostics -e t"


def test_component_functional_check(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[int] = []

    def fake_verify(kube: Any, comp: Any, attempts: int = 10) -> str:
        calls.append(attempts)
        return "job admitted"

    monkeypatch.setattr(comp_mod, "verify", fake_verify)
    comp = _by_name(run_checks(_lab(FakeKube(), components=["kueue"])))["component:kueue"]
    assert comp.ok and comp.detail == "ready, functional check: job admitted"
    assert calls == [1]  # verify never retries
    quick = _by_name(run_checks(_lab(FakeKube(), components=["kueue"]), quick=True))["component:kueue"]
    assert quick.ok and quick.detail == "ready" and calls == [1]


def test_component_functional_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(kube: Any, comp: Any, attempts: int = 10) -> str:
        raise RuntimeError("workload never admitted")

    monkeypatch.setattr(comp_mod, "verify", boom)
    comp = _by_name(run_checks(_lab(FakeKube(), components=["kueue"])))["component:kueue"]
    assert not comp.ok and "workload never admitted" in comp.detail


def test_unknown_component_is_reported_not_raised() -> None:
    comp = _by_name(run_checks(_lab(FakeKube(), components=["gone"])))["component:gone"]
    assert not comp.ok and comp.fix == "kuberep component remove gone -e t"


def _cli(monkeypatch: pytest.MonkeyPatch, lab: Any, *args: str) -> Any:
    from kuberep import cli

    monkeypatch.setattr(cli, "_lab", lambda env: lab)
    return CliRunner().invoke(cli.app, ["verify", *args])


def test_cli_text_and_exit_codes(monkeypatch: pytest.MonkeyPatch, isolated_home: Path) -> None:
    ok = _cli(monkeypatch, _lab(FakeKube()))
    assert ok.exit_code == 0
    assert ok.output.splitlines()[-1] == "verify t: ok (3 passed, 0 failed, 0 skipped)"
    bad = _cli(monkeypatch, _lab(FakeKube(), status="stopped"))
    assert bad.exit_code == 1
    assert "FAIL state" in bad.output


def test_cli_json(monkeypatch: pytest.MonkeyPatch, isolated_home: Path) -> None:
    res = _cli(monkeypatch, _lab(FakeKube(down=True)), "--json")
    assert res.exit_code == 1
    data = json.loads(res.output)
    assert data["env"] == "t" and data["ok"] is False
    assert {c["name"] for c in data["checks"]} == {"state", "api", "nodes"}


def test_recorder_dependency_checked(monkeypatch: pytest.MonkeyPatch) -> None:
    import builtins

    lab = _lab(FakeKube())
    lab.profile.spec = SimpleNamespace(collectors=["recorder"])
    assert _by_name(run_checks(lab))["collector:recorder"].ok
    real_import = builtins.__import__

    def no_pyarrow(name: str, *args: Any, **kwargs: Any) -> Any:
        if name.startswith("pyarrow"):
            raise ImportError(name)
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", no_pyarrow)
    c = _by_name(run_checks(lab))["collector:recorder"]
    assert not c.ok and c.fix == "pip install 'kuberep[datasets]'"
