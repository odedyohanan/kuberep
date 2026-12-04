"""Controller / operator reconciliation scenarios (type ``reconciliation``).

The runner executes a declarative ``ReconciliationTest`` against a controller deployed with
``kuberep deploy``: an object under test (usually a custom resource) is created, changed and deleted;
dependent objects are deleted or tampered with; the controller is restarted or stopped while the
desired state changes. After every step it polls the API until all expectations hold and records the
time from the API write returning to convergence (client-side, ``measured``; resolution = poll
interval + one API round trip). Controller logs are collected into ``logs/`` and, when the component
declares log patterns, reconcile counts and controller-side reconcile durations are parsed from them.

Definition source (first match): scenario parameter ``definition`` (inline mapping) ->
``definition_file`` -> the deployed component's ``spec.test.definition``.
"""

from __future__ import annotations

import contextlib
import logging
import re
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Literal

import yaml
from kubernetes.client.rest import ApiException
from pydantic import Field, ValidationError, model_validator

from ..config import KINDS, Metadata, Strict, format_validation_error
from ..errors import ConfigError, ExperimentError
from ..observe.metrics import Metric, distribution, unavailable
from ..safety import OWNED_LABELS, RUN_LABEL
from .base import RunContext, ScenarioOutcome, ScenarioRunner, register_runner

log = logging.getLogger("kuberep.scenarios.reconciliation")

MISSING = object()
Action = Literal["create", "patch", "delete", "delete-dependent", "patch-dependent", "restart-controller",
                 "stop-controller", "start-controller", "wait"]
CONTROLLER_ACTIONS = {"restart-controller", "stop-controller", "start-controller"}


# --------------------------------------------------------------------------- definition schema


class ObjectRef(Strict):
    apiVersion: str
    kind: str
    name: str


class Expectation(Strict):
    target: str = Field("resource", description="'resource' or a key of `dependents`")
    exists: bool = True
    fields: dict[str, Any] = Field(default_factory=dict, description="dotted path -> value or matcher")


class Step(Strict):
    name: str
    action: Action
    description: str = ""
    target: str | None = Field(None, description="dependent key for *-dependent actions")
    patch: dict[str, Any] | None = Field(None, description="JSON merge patch for patch / patch-dependent")
    expect: list[Expectation] = Field(default_factory=list)
    timeout: float | None = None
    failure: bool = Field(False, description="induced reconciliation failure: expectations describe the "
                                             "error report (counted as error_report_latency_s)")


class ReconciliationTest(Strict):
    apiVersion: Literal["kuberep.dev/v1alpha1"] = "kuberep.dev/v1alpha1"
    kind: Literal["ReconciliationTest"] = "ReconciliationTest"
    metadata: Metadata | None = None
    resource: dict[str, Any]
    dependents: dict[str, ObjectRef] = Field(default_factory=dict)
    suites: dict[str, list[str]] = Field(default_factory=dict)
    steps: list[Step]

    @model_validator(mode="after")
    def _check(self) -> ReconciliationTest:
        r = self.resource
        if not (r.get("apiVersion") and r.get("kind") and (r.get("metadata") or {}).get("name")):
            raise ValueError("resource needs apiVersion, kind and metadata.name")
        if "resource" in self.dependents:
            raise ValueError("'resource' is reserved and cannot be a dependent key")
        names = [s.name for s in self.steps]
        dup = {n for n in names if names.count(n) > 1}
        if dup:
            raise ValueError(f"duplicate step names: {sorted(dup)}")
        for s in self.steps:
            if s.action in ("patch", "patch-dependent") and not s.patch:
                raise ValueError(f"step '{s.name}': action {s.action} needs `patch`")
            needs_target = s.action in ("delete-dependent", "patch-dependent")
            if needs_target and (not s.target or s.target not in self.dependents):
                raise ValueError(f"step '{s.name}': target must be one of dependents {sorted(self.dependents)}")
            for e in s.expect:
                if e.target != "resource" and e.target not in self.dependents:
                    raise ValueError(f"step '{s.name}': unknown expectation target '{e.target}'")
            if s.action == "wait" and not s.expect:
                raise ValueError(f"step '{s.name}': a wait step needs expectations")
        for suite, members in self.suites.items():
            unknown = [m for m in members if m not in names]
            if unknown:
                raise ValueError(f"suite '{suite}' references unknown steps {unknown}")
        return self

    def suite(self, name: str | None) -> list[Step]:
        if not name or (name == "default" and "default" not in self.suites):
            return list(self.steps)
        if name not in self.suites:
            raise ConfigError(f"unknown suite '{name}'", hint=f"suites: {', '.join(sorted(self.suites)) or '(none)'}")
        by_name = {s.name: s for s in self.steps}
        return [by_name[n] for n in self.suites[name]]


KINDS.setdefault("ReconciliationTest", ReconciliationTest)


def parse_definition(data: Any, source: str = "<definition>") -> ReconciliationTest:
    if not isinstance(data, dict):
        raise ConfigError(f"{source}: a ReconciliationTest must be a mapping")
    try:
        return ReconciliationTest.model_validate(data)
    except ValidationError as exc:
        raise ConfigError(format_validation_error(exc, source)) from exc


def load_definition(path: str | Path) -> ReconciliationTest:
    p = Path(path)
    if not p.is_file():
        raise ConfigError(f"reconciliation test definition not found: {p.name}")
    try:
        data = yaml.safe_load(p.read_text())
    except yaml.YAMLError as exc:
        raise ConfigError(f"{p.name}: invalid YAML: {exc}") from exc
    return parse_definition(data, p.name)


# --------------------------------------------------------------------------- matching


def get_path(obj: Any, path: str) -> Any:
    cur = obj
    for part in path.split("."):
        if isinstance(cur, dict) and part in cur:
            cur = cur[part]
        elif isinstance(cur, list) and part.isdigit() and int(part) < len(cur):
            cur = cur[int(part)]
        else:
            return MISSING
    return cur


def _norm(v: Any) -> Any:
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, int | float | str):
        return str(v)
    return v


def match(actual: Any, expected: Any, generation: int | None) -> bool:
    """Compare an observed value with an expected value or matcher.

    Scalars compare by string form (so ``"3"`` matches ``3``); ``$generation`` is the current
    metadata.generation of the object under test; matchers: ``{$exists: bool}``, ``{$contains: s}``,
    ``{$ne: v}``, ``{$regex: r}``.
    """
    if expected == "$generation":
        expected = generation
    if isinstance(expected, dict) and len(expected) == 1 and next(iter(expected)).startswith("$"):
        op, arg = next(iter(expected.items()))
        if op == "$exists":
            return (actual is not MISSING and actual is not None) == bool(arg)
        if actual is MISSING:
            return op == "$ne"
        if op == "$contains":
            return isinstance(actual, str | list) and arg in actual
        if op == "$ne":
            return _norm(actual) != _norm(arg)
        if op == "$regex":
            return isinstance(actual, str) and re.search(str(arg), actual) is not None
        raise ConfigError(f"unknown matcher '{op}'", hint="use $exists, $contains, $ne or $regex")
    if actual is MISSING:
        return False
    return _norm(actual) == _norm(expected)


# --------------------------------------------------------------------------- runner


class _Api:
    """Uniform get/create/patch/delete for any apiVersion/kind via the dynamic client."""

    def __init__(self, ctx: RunContext) -> None:
        from kubernetes.dynamic import DynamicClient

        self.dyn = DynamicClient(ctx.kube.api_client)
        self.ns = ctx.namespace
        self._res: dict[tuple[str, str], Any] = {}

    def res(self, api_version: str, kind: str) -> Any:
        key = (api_version, kind)
        if key not in self._res:
            from kubernetes.dynamic.exceptions import ResourceNotFoundError

            try:
                self._res[key] = self.dyn.resources.get(api_version=api_version, kind=kind)
            except ResourceNotFoundError as exc:
                raise ConfigError(f"the cluster does not serve {kind} ({api_version})",
                                  hint="is the component's CRD installed? `kuberep deploy PATH`") from exc
        return self._res[key]

    def get(self, ref: dict[str, str]) -> dict[str, Any] | None:
        from kubernetes.dynamic.exceptions import NotFoundError

        try:
            return self.res(ref["apiVersion"], ref["kind"]).get(name=ref["name"], namespace=self.ns).to_dict()
        except NotFoundError:
            return None

    def create(self, body: dict[str, Any]) -> dict[str, Any]:
        return self.res(body["apiVersion"], body["kind"]).create(body=body, namespace=self.ns).to_dict()

    def patch(self, ref: dict[str, str], patch: dict[str, Any]) -> dict[str, Any]:
        return self.res(ref["apiVersion"], ref["kind"]).patch(
            body=patch, name=ref["name"], namespace=self.ns, content_type="application/merge-patch+json").to_dict()

    def delete(self, ref: dict[str, str]) -> None:
        from kubernetes.dynamic.exceptions import NotFoundError

        with contextlib.suppress(NotFoundError):  # background propagation: dependents are left to the GC
            self.res(ref["apiVersion"], ref["kind"]).delete(name=ref["name"], namespace=self.ns,
                                                            propagation_policy="Background")


@register_runner
class ReconciliationRunner(ScenarioRunner):
    TYPE = "reconciliation"

    def __init__(self) -> None:
        self.api: _Api | None = None
        self.resource_ref: dict[str, str] | None = None
        self.component: dict[str, Any] | None = None
        self.scaled_down_from: int | None = None
        self.collected_logs: dict[str, str] = {}

    # ------------------------------------------------------------------ resolution

    @staticmethod
    def resolve_component(ctx: RunContext) -> dict[str, Any] | None:
        want = ctx.params.get("component")
        deployed = ctx.deployed or []
        if want:
            rec = next((d for d in deployed if d.get("name") == want), None)
            if rec is None:
                raise ConfigError(f"component '{want}' is not deployed in this environment",
                                  hint=f"deployed: {', '.join(d['name'] for d in deployed) or '(none)'}; "
                                       "`kuberep deploy PATH` first")
            return rec
        if len(deployed) == 1:
            return deployed[0]
        if not deployed:
            return None
        testable = [d for d in deployed if (d.get("test") or {}).get("definition")]
        if len(testable) == 1:
            return testable[0]
        raise ConfigError("several components are deployed; choose one",
                          hint=f"--param component=NAME (deployed: {', '.join(d['name'] for d in deployed)})")

    @staticmethod
    def resolve_definition(ctx: RunContext, component: dict[str, Any] | None) -> tuple[ReconciliationTest, str]:
        p = ctx.params
        if p.get("definition"):
            return parse_definition(p["definition"], "parameter 'definition'"), "parameter:definition"
        if p.get("definition_file"):
            return load_definition(p["definition_file"]), f"file:{Path(str(p['definition_file'])).name}"
        path = ((component or {}).get("test") or {}).get("definition")
        if path:
            return load_definition(path), f"component:{component['name']}:{Path(path).name}"  # type: ignore[index]
        raise ConfigError("no reconciliation test definition",
                          hint="deploy a component whose kuberep-component.yaml sets spec.test.definition, or pass "
                               "--param definition_file=PATH (Python: parameters={'definition': {...}})")

    # ------------------------------------------------------------------ main

    def run(self, ctx: RunContext) -> ScenarioOutcome:
        self.component = self.resolve_component(ctx)
        definition, source = self.resolve_definition(ctx, self.component)
        steps = definition.suite(ctx.params.get("suite"))
        needs_controller = any(s.action in CONTROLLER_ACTIONS for s in steps)
        ctrl = (self.component or {}).get("controller") or {}
        if needs_controller and not (self.component and ctrl.get("deployment")):
            raise ConfigError("controller restart/stop steps need a deployed component with spec.controller.deployment")
        poll = float(ctx.params.get("poll_interval_s") or 0.01)
        step_timeout = float(ctx.params.get("step_timeout_s") or 60)
        self.api = _Api(ctx)
        body = yaml.safe_load(yaml.safe_dump(definition.resource))  # deep copy
        meta = body.setdefault("metadata", {})
        meta["namespace"] = ctx.namespace
        meta["labels"] = {**(meta.get("labels") or {}), **OWNED_LABELS, RUN_LABEL: ctx.run_id}
        self.resource_ref = {"apiVersion": body["apiVersion"], "kind": body["kind"], "name": meta["name"]}
        refs = {"resource": self.resource_ref, **{k: v.model_dump() for k, v in definition.dependents.items()}}
        ctx.artifacts.yaml("reconciliation-test.yaml", {"source": source, "suite": ctx.params.get("suite"),
                                                        "definition": definition.model_dump(mode="json")})
        if self.api.get(self.resource_ref) is not None:
            raise ExperimentError(f"{body['kind']}/{meta['name']} already exists in {ctx.namespace}",
                                  hint="a previous run did not clean up; `kuberep reset` removes it")
        run_start = time.time()
        deadline = time.monotonic() + ctx.timeout
        records: list[dict[str, Any]] = []
        error: str | None = None
        status = "succeeded"
        for step in steps:
            if time.monotonic() > deadline:
                status, error = "timeout", f"scenario timeout ({ctx.timeout:.0f}s) reached before step '{step.name}'"
                break
            rec = self._run_step(ctx, step, body, refs, poll, min(step.timeout or step_timeout,
                                                                    max(1.0, deadline - time.monotonic())))
            records.append(rec)
            log.info("step %s: %s (%.3fs)", step.name, rec["status"], rec.get("latency_s") or 0)
            if rec["status"] != "passed":
                status, error = "failed", f"step '{step.name}' ({step.action}) failed: {rec['error']}"
                break
        self._collect_controller_logs(ctx)
        metrics = self._metrics(ctx, records, steps, run_start, poll)
        ctx.artifacts.jsonl("steps.jsonl", records)
        notes = [
            "Latencies are measured client-side: from the API write (create/patch/delete) returning until a poll "
            f"(every {poll * 1000:.0f} ms) first observes all expectations of the step (an upper bound); "
            "steps.jsonl also records latency_lower_bound_s (start of the last poll that still saw unmet "
            "expectations). Resolution is the poll interval plus the API round trips of one poll.",
            "controller_recovery_s is the time from deleting (or scaling up) the controller pods until the "
            "controller Deployment reports a new available pod (readiness probe passed).",
        ]
        return ScenarioOutcome(
            status=status, metrics=metrics, error=error, semantic_notes=notes,
            limitations=[] if ctrl.get("reconcile_log_pattern") else [
                "reconcile counts unavailable: the component declares no controller.reconcile_log_pattern"],
            inputs={"definition_source": source, "suite": ctx.params.get("suite"),
                    "steps": [s.name for s in steps],
                    "component": {k: (self.component or {}).get(k) for k in
                                  ("name", "image", "image_id", "manifests_sha256", "component_sha256")}},
            details={"steps": records},
        )

    # ------------------------------------------------------------------ steps

    def _run_step(self, ctx: RunContext, step: Step, body: dict[str, Any], refs: dict[str, dict[str, str]],
                  poll: float, timeout: float) -> dict[str, Any]:
        api = self.api
        assert api is not None and self.resource_ref is not None
        rec: dict[str, Any] = {"name": step.name, "action": step.action, "failure_injection": step.failure,
                               "status": "failed", "error": None, "latency_s": None}
        t_req = time.monotonic()
        try:
            if step.action == "create":
                api.create(body)
            elif step.action == "patch":
                api.patch(self.resource_ref, step.patch or {})
            elif step.action == "delete":
                api.delete(self.resource_ref)
            elif step.action == "delete-dependent":
                api.delete(refs[step.target or ""])
            elif step.action == "patch-dependent":
                api.patch(refs[step.target or ""], step.patch or {})
            elif step.action in CONTROLLER_ACTIONS:
                rec["controller_recovery_s"] = self._controller_action(ctx, step.action, timeout)
        except (ApiException, ExperimentError, ConfigError) as exc:
            rec["error"] = f"{type(exc).__name__}: {getattr(exc, 'reason', None) or exc}"
            return rec
        except Exception as exc:  # noqa: BLE001 - dynamic client raises its own ApiException subclasses
            rec["error"] = f"{type(exc).__name__}: {str(exc).splitlines()[0] if str(exc) else ''}"
            return rec
        t0 = time.monotonic()
        rec["action_s"] = round(t0 - t_req, 4)
        if not step.expect:
            rec["status"] = "passed"  # nothing to converge to: no latency sample
            return rec
        if step.action == "start-controller" and rec.get("controller_recovery_s") is not None:
            t0 = t_req  # catch-up convergence counts from the moment the controller was started
        polls = 0
        last: list[str] = []
        last_unmet_at = t0  # convergence happened in (last_unmet_at, now]: the measurement's resolution
        while True:
            polls += 1
            t_poll = time.monotonic()
            ok, last = self._check(step, refs)
            now = time.monotonic()
            if ok:
                rec.update(status="passed", latency_s=round(now - t0, 4), polls=polls,
                           latency_lower_bound_s=round(last_unmet_at - t0, 4))
                return rec
            last_unmet_at = t_poll
            if now - t0 > timeout:
                rec.update(error=f"timed out after {timeout:.0f}s; unmet: " + "; ".join(last), polls=polls)
                return rec
            time.sleep(poll)

    def _check(self, step: Step, refs: dict[str, dict[str, str]]) -> tuple[bool, list[str]]:
        api = self.api
        assert api is not None and self.resource_ref is not None
        resource = api.get(self.resource_ref)
        generation = (resource or {}).get("metadata", {}).get("generation")
        unmet: list[str] = []
        cache: dict[str, Any] = {"resource": resource}
        for e in step.expect:
            if e.target not in cache:
                cache[e.target] = api.get(refs[e.target])
            obj = cache[e.target]
            ref = refs[e.target]
            label = f"{ref['kind']}/{ref['name']}"
            if (obj is not None) != e.exists:
                unmet.append(f"{label} {'missing' if e.exists else 'still exists'}")
                continue
            for path, want in e.fields.items():
                got = get_path(obj, path)
                if not match(got, want, generation):
                    shown = "<missing>" if got is MISSING else repr(got)
                    want_s = f"{want!r} (= {generation})" if want == "$generation" else repr(want)
                    unmet.append(f"{label} {path}: expected {want_s}, got {shown}")
        return not unmet, unmet

    # ------------------------------------------------------------------ controller

    def _controller_pods(self, ctx: RunContext) -> tuple[str, Any, list[Any]]:
        assert self.component is not None
        ns = self.component["namespace"]
        name = self.component["controller"]["deployment"]
        dep = ctx.kube.apps.read_namespaced_deployment(name, ns)
        sel = ",".join(f"{k}={v}" for k, v in (dep.spec.selector.match_labels or {}).items())
        pods = ctx.kube.core.list_namespaced_pod(ns, label_selector=sel).items
        return ns, dep, pods

    def _controller_action(self, ctx: RunContext, action: str, timeout: float) -> float | None:
        ns, dep, pods = self._controller_pods(ctx)
        name = dep.metadata.name
        kube = ctx.kube
        self._collect_controller_logs(ctx, pods)
        if action == "stop-controller":
            self.scaled_down_from = dep.spec.replicas if dep.spec.replicas is not None else 1
            kube.apps.patch_namespaced_deployment_scale(name, ns, {"spec": {"replicas": 0}})
            kube.wait_for("controller pods gone", lambda: not self._controller_pods(ctx)[2], timeout, interval=0.2,
                          error=ExperimentError)
            return None
        t0 = time.monotonic()
        old = {p.metadata.uid for p in pods}
        if action == "restart-controller":
            for p in pods:
                kube.core.delete_namespaced_pod(p.metadata.name, ns)
        else:  # start-controller
            replicas = self.scaled_down_from or 1
            kube.apps.patch_namespaced_deployment_scale(name, ns, {"spec": {"replicas": replicas}})
            self.scaled_down_from = None

        def recovered() -> bool:
            _, d, current = self._controller_pods(ctx)
            fresh = [p for p in current if p.metadata.uid not in old and p.metadata.deletion_timestamp is None
                     and any(c.type == "Ready" and c.status == "True" for c in (p.status.conditions or []))]
            want = d.spec.replicas if d.spec.replicas is not None else 1
            return len(fresh) >= want and kube.deployment_ready(ns, name)

        kube.wait_for(f"controller {ns}/{name} to recover", recovered, timeout, interval=0.1, error=ExperimentError)
        return round(time.monotonic() - t0, 4)

    def _collect_controller_logs(self, ctx: RunContext, pods: list[Any] | None = None) -> None:
        if not self.component or not (self.component.get("controller") or {}).get("deployment"):
            return
        try:
            ns, _, current = self._controller_pods(ctx)
        except ApiException:
            return
        for p in pods if pods is not None else current:
            for c in p.spec.containers:
                try:
                    text = ctx.kube.core.read_namespaced_pod_log(p.metadata.name, ns, container=c.name, timestamps=True)
                except ApiException:
                    continue
                key = f"logs/{p.metadata.name}-{c.name}.log"
                self.collected_logs[key] = text
                ctx.artifacts.text(key, text)

    # ------------------------------------------------------------------ metrics

    def _metrics(self, ctx: RunContext, records: list[dict[str, Any]], steps: list[Step], run_start: float,
                 poll: float) -> list[Metric]:
        src = f"client-side API polling every {poll * 1000:.0f} ms after the write returned"
        by_action: dict[str, list[float]] = {}
        for r in records:
            if r["status"] != "passed" or r["latency_s"] is None:
                continue
            key = "error" if r["failure_injection"] else r["action"]
            by_action.setdefault(key, []).append(r["latency_s"])
        reconcile = by_action.get("create", []) + by_action.get("patch", [])
        out = [
            Metric(name="reconcile_latency_s", value=distribution(reconcile), unit="s", provenance="measured",
                   source=src, samples=len(reconcile),
                   description="create/patch of the object under test -> all expected dependent/status state observed"),
        ]

        def add(name: str, vals: list[float], desc: str, source: str = src) -> None:
            if vals:
                out.append(Metric(name=name, value=distribution(vals), unit="s", provenance="measured",
                                  source=source, samples=len(vals), description=desc))
            else:
                out.append(unavailable(name, "no passed step of this kind in the executed suite", "s"))

        add("create_convergence_s", by_action.get("create", []), "create -> desired state observed")
        add("update_convergence_s", by_action.get("patch", []), "spec change -> desired state observed")
        add("self_heal_s", by_action.get("delete-dependent", []) + by_action.get("patch-dependent", []),
            "dependent deleted/tampered -> restored")
        add("error_report_latency_s", by_action.get("error", []), "invalid spec -> error reported in status")
        add("garbage_collection_s", by_action.get("delete", []), "object deleted -> dependents gone")
        add("controller_recovery_s", [r["controller_recovery_s"] for r in records
                                      if r.get("controller_recovery_s") is not None],
            "controller pods deleted / scaled up -> new pod available",
            source="client-side polling of the controller Deployment and pods every 100 ms")
        add("catch_up_convergence_s", by_action.get("start-controller", []),
            "controller started after missing changes -> desired state observed")
        passed = sum(1 for r in records if r["status"] == "passed")
        out.append(Metric(name="steps_passed", value=passed, provenance="measured", source="runner",
                          description=f"of {len(steps)} steps in the suite"))
        out.append(Metric(name="steps_total", value=len(steps), provenance="measured", source="runner"))
        out += self._log_metrics(ctx, run_start)
        return out

    def _log_metrics(self, ctx: RunContext, run_start: float) -> list[Metric]:
        ctrl = (self.component or {}).get("controller") or {}
        ok_pat, err_pat = ctrl.get("reconcile_log_pattern"), ctrl.get("error_log_pattern")
        out: list[Metric] = []
        if self.component and ctrl.get("deployment"):
            try:
                _, _, pods = self._controller_pods(ctx)
                restarts = sum(cs.restart_count for p in pods for cs in (p.status.container_statuses or []))
                out.append(Metric(name="controller_container_restarts", value=restarts, provenance="measured",
                                  source="pod status restartCount of current controller pods",
                                  description="crash restarts (not the deliberate pod deletions)"))
            except ApiException:
                pass
        if not ok_pat:
            return out + [unavailable("reconcile_count", "component declares no controller.reconcile_log_pattern")]
        lines = [ln for text in self.collected_logs.values() for ln in _lines_since(text, run_start)]
        ok_re = re.compile(ok_pat)
        durations: list[float] = []
        count = 0
        for ln in lines:
            m = ok_re.search(ln)
            if m:
                count += 1
                if "duration_ms" in ok_re.groupindex and m.group("duration_ms"):
                    durations.append(float(m.group("duration_ms")) / 1000.0)
        src = "controller logs (lines matching the component's reconcile_log_pattern during the run)"
        out.append(Metric(name="reconcile_count", value=count, provenance="measured", source=src,
                          description="successful reconciles logged by the controller during the run"))
        if err_pat:
            err_re = re.compile(err_pat)
            out.append(Metric(name="reconcile_error_count", value=sum(1 for ln in lines if err_re.search(ln)),
                              provenance="measured", source=src.replace("reconcile_log_pattern", "error_log_pattern"),
                              description="failed reconciles logged by the controller during the run"))
        if durations:
            out.append(Metric(name="controller_reconcile_duration_s", value=distribution(durations), unit="s",
                              provenance="measured", source="controller-reported duration_ms in its logs",
                              samples=len(durations), description="time the controller spent in one reconcile"))
        return out

    # ------------------------------------------------------------------ cleanup

    def cleanup(self, ctx: RunContext) -> dict[str, Any]:
        if self.scaled_down_from is not None and self.component:
            try:
                ns, dep, _ = self._controller_pods(ctx)
                ctx.kube.apps.patch_namespaced_deployment_scale(dep.metadata.name, ns,
                                                                {"spec": {"replicas": self.scaled_down_from}})
            except Exception as exc:  # noqa: BLE001
                log.warning("could not restore controller replicas: %s", exc)
        if self.api is not None and self.resource_ref is not None:
            try:
                self.api.delete(self.resource_ref)
            except Exception as exc:  # noqa: BLE001
                log.warning("could not delete %s: %s", self.resource_ref, exc)
        return super().cleanup(ctx)


def _lines_since(text: str, since_epoch: float) -> list[str]:
    """Log lines (``kubectl logs --timestamps`` format) at or after ``since_epoch``."""
    out = []
    for ln in text.splitlines():
        ts, _, rest = ln.partition(" ")
        try:
            t = _parse_ts(ts)
        except ValueError:
            continue
        if t >= since_epoch - 0.001:
            out.append(rest)
    return out


def _parse_ts(ts: str) -> float:
    # RFC3339 with up to nanoseconds: 2026-12-04T10:00:00.123456789Z
    ts = ts.rstrip("Z")
    if "." in ts:
        head, frac = ts.split(".", 1)
        ts = f"{head}.{frac[:6]}"
    return datetime.fromisoformat(ts + "+00:00").timestamp()
