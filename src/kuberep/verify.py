"""``kuberep verify``: is this environment usable right now? One result per check, with a fix.

Checks, in order (later checks are skipped once the API is unreachable):

1. ``state``      - the environment is recorded as ready.
2. ``api``        - the API server answers (and, for managed envs, carries this env's identity marker).
3. ``nodes``      - every node is Ready and at least the topology's node count exists.
4. ``component:<name>`` - each installed component's CRDs exist, deployments are available and
   webhook services have endpoints; then its functional check runs once (skipped with ``quick``).

Nothing here waits or retries: verify reports the current state, quickly, so an agent never
debugs a broken environment blind.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:  # pragma: no cover
    from .lab import Lab


@dataclass
class Check:
    name: str
    ok: bool
    detail: str = ""
    fix: str | None = None
    skipped: bool = False

    def line(self) -> str:
        word = "SKIP" if self.skipped else ("PASS" if self.ok else "FAIL")
        text = f"{word} {self.name}"
        if self.detail:
            text += f": {self.detail}"
        if self.fix and not self.ok and not self.skipped:
            text += f"; fix: {self.fix}"
        return text

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


def _ready(node: Any) -> bool:
    return any(c.type == "Ready" and c.status == "True" for c in (node.status.conditions or []))


def _component_check(lab: Lab, name: str, quick: bool) -> Check:
    from . import components as comp_mod

    env = lab.name
    fix_logs = f"kuberep diagnostics -e {env}"
    try:
        comp = lab.catalog.component(name)
    except Exception as exc:  # noqa: BLE001 - the catalog entry may have been removed since `up`
        return Check(f"component:{name}", False, f"not in the catalog ({exc.args[0]})",
                     fix=f"kuberep component remove {name} -e {env}")
    from .components import external

    if external.is_external(comp):
        try:
            detail = external.handler_for(comp).check(lab, comp, functional=not quick)
        except Exception as exc:  # noqa: BLE001 - report, never raise
            return Check(f"component:{name}", False, str(exc), fix=f"kuberep component install {name} -e {env}")
        return Check(f"component:{name}", True, detail)
    kube = lab.kube
    r = comp.spec.readiness
    ns = comp.spec.namespace or "default"
    problems: list[str] = []
    problems += [f"CRD {c} missing" for c in r.crds if not kube.crd_exists(c)]
    problems += [f"deployment {ns}/{d} not available" for d in r.deployments if not kube.deployment_ready(ns, d)]
    problems += [f"webhook service {ns}/{s} has no endpoints" for s in r.webhooks
                 if not kube.service_has_endpoints(ns, s)]
    if problems:
        return Check(f"component:{name}", False, "; ".join(problems), fix=fix_logs)
    if quick or not comp.spec.functional_check:
        detail = "ready" + ("" if comp.spec.functional_check else " (no functional check defined)")
        return Check(f"component:{name}", True, detail)
    try:
        result = comp_mod.verify(kube, comp, attempts=1)
    except Exception as exc:  # noqa: BLE001 - report, never raise
        return Check(f"component:{name}", False, f"functional check failed: {exc}", fix=fix_logs)
    return Check(f"component:{name}", True, f"ready, functional check: {result}")


def run_checks(lab: Lab, *, quick: bool = False) -> list[Check]:
    env = lab.name
    checks: list[Check] = []
    status = lab.state.status
    if status != "ready":
        fix = {"stopped": f"kuberep start -e {env}",
               "destroyed": f"kuberep up {lab.profile.metadata.name} -e {env}"}.get(
            status, f"kuberep down -e {env} --yes && kuberep up {lab.profile.metadata.name} -e {env}")
        checks.append(Check("state", False, f"environment is '{status}'", fix=fix))
        return checks
    checks.append(Check("state", True, "ready"))

    try:
        version = lab.kube.server_version()
    except Exception as exc:  # noqa: BLE001
        fix = f"kuberep start -e {env}" if lab.backend_name != "existing" else "check the cluster and its context"
        checks.append(Check("api", False, f"unreachable ({type(exc).__name__}: {str(exc).splitlines()[0][:160]})",
                            fix=fix))
        for c in ["nodes", *(f"component:{n}" for n in lab.state.components)]:
            checks.append(Check(c, False, "not checked: API unreachable", skipped=True))
        return checks
    checks.append(Check("api", True, version))

    try:
        nodes = lab.kube.nodes()
    except Exception as exc:  # noqa: BLE001
        checks.append(Check("nodes", False, f"cannot list nodes: {exc}", fix=f"kuberep diagnostics -e {env}"))
    else:
        ready = sum(1 for n in nodes if _ready(n))
        expected = lab.topology.total()
        not_ready = [n.metadata.name for n in nodes if not _ready(n)]
        if not_ready or ready < expected:
            detail = f"{ready}/{max(len(nodes), expected)} Ready"
            if not_ready:
                detail += f" (not ready: {', '.join(not_ready[:5])}{', ...' if len(not_ready) > 5 else ''})"
            checks.append(Check("nodes", False, detail, fix=f"kuberep diagnostics -e {env}"))
        else:
            checks.append(Check("nodes", True, f"{ready} Ready"))

    collectors = list(getattr(getattr(lab.profile, "spec", None), "collectors", None) or [])
    if "recorder" in collectors:
        try:
            import pyarrow  # noqa: F401
        except ImportError:
            checks.append(Check("collector:recorder", False, "pyarrow is not installed",
                                fix="pip install 'kuberep[datasets]'"))
        else:
            checks.append(Check("collector:recorder", True, "pyarrow available"))

    for name in lab.state.components:
        try:
            checks.append(_component_check(lab, name, quick))
        except Exception as exc:  # noqa: BLE001
            checks.append(Check(f"component:{name}", False, str(exc), fix=f"kuberep diagnostics -e {env}"))
    return checks


def summary(checks: list[Check]) -> dict[str, Any]:
    failed = [c for c in checks if not c.ok and not c.skipped]
    return {
        "ok": not failed and not any(c.skipped for c in checks),
        "passed": sum(1 for c in checks if c.ok),
        "failed": len(failed),
        "skipped": sum(1 for c in checks if c.skipped),
        "checks": [c.as_dict() for c in checks],
    }
