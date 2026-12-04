"""Result honesty of ``execution.execute``: runner outcome / exception -> result status mapping.

No cluster: the Lab, kube client, catalog scenario, runner and collectors are fakes. ``execute`` itself
runs for real (env lock, SIGTERM routing, artifact writer, seed handling, finally-block).
"""

from __future__ import annotations

import json
import os
import signal
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import yaml

from kuberep import execution
from kuberep.errors import ConfigError, ExperimentTimeout
from kuberep.observe.metrics import Metric
from kuberep.scenarios.base import ScenarioOutcome, ScenarioRunner

SCENARIO_TYPE = "honesty-fake"


class FakeKube:
    def __init__(self) -> None:
        self.diagnostics: list[Path] = []
        self.namespaces: list[str] = []

    def namespace_exists(self, ns: str) -> bool:  # no leftover runs
        return False

    def ensure_namespace(self, ns: str) -> None:
        self.namespaces.append(ns)

    def dump_diagnostics(self, path: Path, namespaces: list[str]) -> None:
        self.diagnostics.append(path)

    def server_version(self) -> str:
        return "v1.31.0"


class Recorder:
    """Shared, per-test record of what the fake runner/collectors saw."""

    def __init__(self) -> None:
        self.calls: list[str] = []
        self.ctx_seed: int | None = None
        self.behavior: Any = None
        self.cleanup_info: dict[str, Any] = {"cleanup_seconds": 0.1, "pods_remaining": 0}


def make_runner(rec: Recorder) -> type[ScenarioRunner]:
    class FakeRunner(ScenarioRunner):
        TYPE = SCENARIO_TYPE

        def run(self, ctx):  # type: ignore[override]
            rec.calls.append("run")
            rec.ctx_seed = ctx.seed
            b = rec.behavior
            if isinstance(b, BaseException) or (isinstance(b, type) and issubclass(b, BaseException)):
                raise b
            if callable(b):
                return b()
            return b

        def cleanup(self, ctx):  # type: ignore[override]
            rec.calls.append("cleanup")
            if isinstance(rec.cleanup_info, BaseException):
                raise rec.cleanup_info
            return rec.cleanup_info

    return FakeRunner


def make_collector(rec: Recorder, name: str) -> type:
    class FakeCollector:
        NAME = name

        def start(self, ctx: Any) -> None:
            rec.calls.append(f"start:{name}")

        def stop(self, ctx: Any, run_objects: Any) -> list[Metric]:
            rec.calls.append(f"stop:{name}")
            return [Metric(name=f"collected_{name}", value=1, provenance="measured")]

    return FakeCollector


@pytest.fixture
def harness(tmp_path, monkeypatch):
    rec = Recorder()
    monkeypatch.setitem(execution.RUNNERS, SCENARIO_TYPE, make_runner(rec))
    monkeypatch.setattr(execution, "COLLECTORS", {n: make_collector(rec, n) for n in execution.DEFAULT_COLLECTORS})
    monkeypatch.setattr(execution, "_write_context", lambda lab, art, scenario: None)
    monkeypatch.setattr(execution, "kuberep_revision", lambda: {"version": "test"})

    sc = SimpleNamespace(
        metadata=SimpleNamespace(name="fake-scenario"),
        spec=SimpleNamespace(requires_capabilities=[], requires_components=[], type=SCENARIO_TYPE, timeout=60),
        resolve_parameters=lambda params, smoke=False: dict(params or {}),
    )
    lab = SimpleNamespace(
        name="env", backend_name="kwok", kubernetes_version=None, backend=None, capabilities=set(),
        catalog=SimpleNamespace(scenario=lambda name: sc),
        state=SimpleNamespace(components=[], stack=None, dir=tmp_path / "env", deployed=[]),
        _resolve_trace=lambda sc, params, source, trace: (source, trace),
        kube=FakeKube(),
        results_dir=tmp_path / "results",
        profile=SimpleNamespace(spec=SimpleNamespace(collectors=None, scheduling_stack=None, scenarios=[],
                                                     workload_sources=[], components=[]),
                                metadata=SimpleNamespace(name="prof"), model_dump=lambda mode=None: {"p": 1}),
        topology=SimpleNamespace(model_dump=lambda mode=None: {"pools": []}),
    )
    return SimpleNamespace(rec=rec, lab=lab)


def run(h, **kw):
    return execution.execute(h.lab, "fake-scenario", **{"seed": 7, **kw})


def summary(result) -> dict[str, Any]:
    return json.loads((result.directory / "summary.json").read_text())


def assert_finally_ran(h, result) -> None:
    """Collectors stopped, cleanup ran, artifacts finalized - in every outcome."""
    assert "cleanup" in h.rec.calls
    assert {"stop:kubernetes-events", "stop:node-inventory"} <= set(h.rec.calls)
    assert result.details.get("cleanup") == h.rec.cleanup_info
    assert summary(result)["status"] == result.status
    assert (result.directory / "metrics.json").exists()
    assert execution._HELD == {}  # env lock released


def test_succeeded_runner_maps_to_succeeded_and_no_diagnostics(harness):
    harness.rec.behavior = ScenarioOutcome(status="succeeded",
                                           metrics=[Metric(name="m", value=3, provenance="measured")])
    r = run(harness)
    assert r.status == "succeeded" and r.ok and r.error is None
    assert r.value("m") == 3
    # collector metrics are added; runner metrics come first
    assert [m.name for m in r.metrics][:1] == ["m"]
    assert r.value("collected_node-inventory") == 1
    assert harness.lab.kube.diagnostics == []
    assert_finally_ran(harness, r)


def test_incomplete_runner_is_not_ok(harness):
    harness.rec.behavior = ScenarioOutcome(status="incomplete", error="no progress for 30s")
    r = run(harness)
    assert r.status == "incomplete"
    assert not r.ok
    assert r.error == "no progress for 30s"
    with pytest.raises(Exception, match="incomplete"):
        r.assert_success()
    assert len(harness.lab.kube.diagnostics) == 1  # diagnostics on any non-success
    assert_finally_ran(harness, r)


@pytest.mark.parametrize("exc", [ExperimentTimeout("waited too long"), TimeoutError("socket timed out")])
def test_timeouts_map_to_timeout(harness, exc):
    harness.rec.behavior = exc
    r = run(harness)
    assert r.status == "timeout"
    assert not r.ok
    assert str(exc) in r.error
    assert len(harness.lab.kube.diagnostics) == 1
    assert_finally_ran(harness, r)


def test_empty_timeout_message_gets_default(harness):
    harness.rec.behavior = TimeoutError()
    r = run(harness)
    assert (r.status, r.error) == ("timeout", "timed out")


def test_kuberep_error_maps_to_failed(harness):
    harness.rec.behavior = ConfigError("bad parameter")
    r = run(harness)
    assert r.status == "failed"
    assert "bad parameter" in r.error
    assert_finally_ran(harness, r)


def test_unexpected_exception_maps_to_failed_with_type_name(harness):
    harness.rec.behavior = ZeroDivisionError("division by zero")
    r = run(harness)
    assert r.status == "failed"
    assert r.error == "ZeroDivisionError: division by zero"
    assert_finally_ran(harness, r)


def test_keyboard_interrupt_is_recorded_then_reraised(harness):
    harness.rec.behavior = KeyboardInterrupt
    with pytest.raises(KeyboardInterrupt):
        run(harness)
    assert "cleanup" in harness.rec.calls
    assert "stop:node-inventory" in harness.rec.calls
    (run_dir,) = list((harness.lab.results_dir).iterdir())
    s = json.loads((run_dir / "summary.json").read_text())
    assert s["status"] == "interrupted"
    assert "interrupted" in s["error"]
    assert execution._HELD == {}


def test_sigterm_is_routed_through_interrupt_path(harness):
    prev = signal.getsignal(signal.SIGTERM)

    def sigterm():
        os.kill(os.getpid(), signal.SIGTERM)
        return ScenarioOutcome(status="succeeded")  # pragma: no cover - the signal raises first

    harness.rec.behavior = sigterm
    with pytest.raises(KeyboardInterrupt):
        run(harness)
    assert "cleanup" in harness.rec.calls
    (run_dir,) = list((harness.lab.results_dir).iterdir())
    assert json.loads((run_dir / "summary.json").read_text())["status"] == "interrupted"
    assert signal.getsignal(signal.SIGTERM) is prev  # handler restored


def test_cleanup_failure_and_leftover_pods_become_limitations(harness):
    harness.rec.behavior = ScenarioOutcome(status="succeeded")
    harness.rec.cleanup_info = {"cleanup_seconds": 120.0, "pods_remaining": 3}
    r = run(harness)
    assert r.status == "succeeded"
    assert any("cleanup left 3 pod(s)" in lim for lim in r.limitations)


def test_cleanup_exception_does_not_mask_status(harness):
    harness.rec.behavior = ScenarioOutcome(status="succeeded")
    harness.rec.cleanup_info = RuntimeError("api down")
    r = run(harness)
    assert r.status == "succeeded"
    assert "cleanup" in harness.rec.calls
    assert any(lim.startswith("cleanup failed: api down") for lim in r.limitations)
    assert summary(r)["status"] == "succeeded"


def test_collector_failure_is_a_limitation_not_a_status_change(harness, monkeypatch):
    harness.rec.behavior = ScenarioOutcome(status="succeeded")
    bad = make_collector(harness.rec, "node-inventory")
    bad.stop = lambda self, ctx, objs: (_ for _ in ()).throw(RuntimeError("no nodes"))
    monkeypatch.setitem(execution.COLLECTORS, "node-inventory", bad)
    r = run(harness)
    assert r.status == "succeeded"
    assert "collector node-inventory failed: no nodes" in r.limitations


def test_runner_metric_wins_over_collector_metric_of_same_name(harness):
    harness.rec.behavior = ScenarioOutcome(
        status="succeeded", metrics=[Metric(name="collected_node-inventory", value=99, provenance="measured")])
    r = run(harness)
    assert [m.value for m in r.metrics if m.name == "collected_node-inventory"] == [99]


def test_seed_is_generated_and_recorded_when_none(harness, monkeypatch):
    monkeypatch.setattr(execution.secrets, "randbelow", lambda n: 424242)
    harness.rec.behavior = ScenarioOutcome(status="succeeded")
    r = execution.execute(harness.lab, "fake-scenario", seed=None)
    assert harness.rec.ctx_seed == 424242
    assert r.inputs["seed"] == 424242
    eff = yaml.safe_load((r.directory / "effective-config.yaml").read_text())
    assert eff["workload"]["seed"] == 424242
    assert summary(r)["inputs"]["seed"] == 424242


def test_given_seed_is_passed_through(harness):
    harness.rec.behavior = ScenarioOutcome(status="succeeded")
    r = run(harness, seed=7)
    assert harness.rec.ctx_seed == 7 and r.inputs["seed"] == 7


def test_fingerprint_stable_for_same_inputs_and_sensitive_to_parameters(harness):
    harness.rec.behavior = ScenarioOutcome(status="succeeded")
    a = run(harness, parameters={"jobs": 5})
    b = run(harness, parameters={"jobs": 5})
    c = run(harness, parameters={"jobs": 6})
    assert a.inputs["inputs_fingerprint"] == b.inputs["inputs_fingerprint"]
    assert a.inputs["inputs_fingerprint"] != c.inputs["inputs_fingerprint"]


def test_runner_inputs_are_merged_and_run_objects_not_persisted(harness):
    harness.rec.behavior = ScenarioOutcome(status="succeeded", inputs={"workload_checksum": "abc"},
                                           details={"run_objects": ["a", "b"], "jobs": []})
    r = run(harness)
    assert r.inputs["workload_checksum"] == "abc"
    assert r.inputs["seed"] == 7
    assert "run_objects" not in r.details
    assert "nondeterminism" in r.inputs and "clock" in r.inputs
