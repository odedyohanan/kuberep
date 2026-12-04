"""Controlled-failure scenarios (type ``resilience``): deterministic service failure under live traffic.

Same call graph and fortio load generator as the ``network`` runner, with a per-request access log.
At ``fault_at_s`` seconds after the load generator starts, the named call-graph node (``target``:
svcN | entry | leaf) is failed natively through the Kubernetes API - no extra component:

    pod-kill       delete the target's pods (grace ``kill_grace_s``, default 0 = SIGKILL); the
                   Deployment controller replaces them
    scale-to-zero  scale the target Deployment to 0 for ``outage_s`` seconds, then back

Only objects labelled ``kuberep.dev/owned-by=kuberep`` *and* this run's ``kuberep.dev/run`` are
touched. While traffic runs, the target's Endpoints and replacement pods are polled (100 ms) and
Kubernetes events are collected afterwards.

Clocks: request timestamps in the fortio access log come from the load generator's node clock.
The fault is issued from the host. On kind the node clock offset is measured with
``docker exec <node> date`` (minimum round trip of several probes) and the fault time is shifted
into the node clock; offset and its uncertainty (half the round trip) are reported.
"""

from __future__ import annotations

import logging
import time
from typing import Any

from kubernetes.client.rest import ApiException

from .. import tools
from ..errors import ConfigError
from ..observe.metrics import Metric, percentile, unavailable
from ..safety import RUN_LABEL, assert_owned
from .base import RunContext, ScenarioOutcome, register_runner
from .network import SERVICE_LABEL, Deployment, NetworkRunner, pod_ready, pods_of, resolve_target, run_suffix

log = logging.getLogger("kuberep.scenarios.resilience")

FAULTS = ("pod-kill", "scale-to-zero")


def estimate_clock_offset(node: str, probes: int = 5) -> tuple[float, float] | None:
    """(node_clock - host_clock, uncertainty) in seconds, via docker exec on a kind node container."""
    best: tuple[float, float] | None = None
    for _ in range(probes):
        t0 = time.time()
        proc = tools.run(["docker", "exec", node, "date", "+%s.%N"], check=False, quiet=True, timeout=20)
        t1 = time.time()
        try:
            node_t = float(proc.stdout.strip())
        except ValueError:
            continue
        rtt = t1 - t0
        if best is None or rtt / 2 < best[1]:
            best = (node_t - (t0 + t1) / 2, rtt / 2)
    return best


def recovery_analysis(access: list[dict[str, Any]], fault_ns: int, steady_window_s: float = 2.0) -> dict[str, Any]:
    """Error window and recovery from a fortio access log (timestamps = request start, ns).

    first_error_s        first failed request (start) after the fault, relative to the fault
    error_window_s       last failed - first failed request start (0 if a single failure)
    time_to_first_success_s  first success after the first failure, relative to the fault
    recovery_time_s      first success after the *last* failure (i.e. start of the final all-success
                         streak), relative to the fault; None if that streak is shorter than
                         ``steady_window_s`` (recovery not confirmed before the load ended)
    """
    if not access:
        return {"requests": 0}
    before = [r for r in access if r["timestamp"] < fault_ns]
    after = [r for r in access if r["timestamp"] >= fault_ns]
    fails = [r for r in after if not r.get("ok")]
    end_ns = access[-1]["timestamp"]
    out: dict[str, Any] = {
        "requests": len(access),
        "requests_before_fault": len(before),
        "failed_before_fault": sum(1 for r in before if not r.get("ok")),
        "requests_after_fault": len(after),
        "failed_after_fault": len(fails),
        "error_codes_after_fault": {},
        "observed_after_fault_s": round((end_ns - fault_ns) / 1e9, 3) if after else 0.0,
        "first_error_s": None, "last_error_s": None, "error_window_s": 0.0,
        "time_to_first_success_s": None, "recovery_time_s": None, "recovered": False,
    }
    for r in fails:
        code = str(r.get("details", "?"))
        out["error_codes_after_fault"][code] = out["error_codes_after_fault"].get(code, 0) + 1
    if not after:
        return out
    if not fails:
        out["recovery_time_s"] = 0.0
        out["recovered"] = True
        return out
    first, last = fails[0]["timestamp"], fails[-1]["timestamp"]
    out["first_error_s"] = round((first - fault_ns) / 1e9, 4)
    out["last_error_s"] = round((last - fault_ns) / 1e9, 4)
    out["error_window_s"] = round((last - first) / 1e9, 4)
    s1 = next((r for r in after if r.get("ok") and r["timestamp"] > first), None)
    if s1 is not None:
        out["time_to_first_success_s"] = round((s1["timestamp"] - fault_ns) / 1e9, 4)
    s2 = next((r for r in after if r.get("ok") and r["timestamp"] > last), None)
    if s2 is not None and (end_ns - s2["timestamp"]) / 1e9 >= steady_window_s:
        out["recovery_time_s"] = round((s2["timestamp"] - fault_ns) / 1e9, 4)
        out["recovered"] = True
    return out


def latency_window(access: list[dict[str, Any]], lo_ns: int | None, hi_ns: int | None) -> dict[str, Any]:
    vals = [r["latency"] * 1000 for r in access if r.get("ok")
            and (lo_ns is None or r["timestamp"] >= lo_ns) and (hi_ns is None or r["timestamp"] < hi_ns)]
    return {"count": len(vals), "p50_ms": _r(percentile(vals, 50)), "p99_ms": _r(percentile(vals, 99))}


def _r(v: float | None) -> float | None:
    return None if v is None else round(v, 4)


def timeline(access: list[dict[str, Any]], fault_ns: int, bucket_s: float = 1.0) -> list[dict[str, Any]]:
    """Per-bucket ok/failed counts relative to the fault (negative = before)."""
    rows: dict[int, dict[str, Any]] = {}
    for r in access:
        b = int((r["timestamp"] - fault_ns) // int(bucket_s * 1e9))
        row = rows.setdefault(b, {"t_rel_fault_s": b * bucket_s, "ok": 0, "failed": 0})
        row["ok" if r.get("ok") else "failed"] += 1
    return [rows[k] for k in sorted(rows)]


@register_runner
class ResilienceRunner(NetworkRunner):
    TYPE = "resilience"
    ACCESS_LOG_DEFAULT = True

    def settings(self, ctx: RunContext) -> dict[str, Any]:
        s = super().settings(ctx)
        p = ctx.params
        s.update({
            "access_log": True,
            "fault": str(p.get("fault", "pod-kill")),
            "target": str(p.get("target", "leaf")),
            "fault_at_s": float(p.get("fault_at_s", 10)),
            "outage_s": float(p.get("outage_s", 5)),
            "kill_grace_s": int(p.get("kill_grace_s", 0)),
            "steady_window_s": float(p.get("steady_window_s", 2)),
        })
        if s["fault"] not in FAULTS:
            raise ConfigError(f"unknown fault '{s['fault']}'", hint=f"one of {', '.join(FAULTS)}")
        if not 0 < s["fault_at_s"] < s["duration_s"]:
            raise ConfigError("fault_at_s must be inside the load duration (0 < fault_at_s < duration_s)")
        return s

    # -- fault injection ---------------------------------------------------------------

    def _owned_pods(self, ctx: RunContext, name: str) -> list[Any]:
        pods = pods_of(ctx, f"{SERVICE_LABEL}={name},{RUN_LABEL}={ctx.run_id}")
        for p in pods:
            assert_owned(p.metadata.labels, f"pod {p.metadata.name}")
        return pods

    def inject(self, ctx: RunContext, s: dict[str, Any], d: Deployment, client_pod: Any) -> dict[str, Any]:
        target = resolve_target(d.nodes, s["target"])
        side: dict[str, Any] = {"target": target.logical, "fault": s["fault"]}
        if ctx.backend is not None and getattr(ctx.backend, "NAME", "") in ("kind", "hybrid") \
                and client_pod.spec.node_name:
            side["clock"] = estimate_clock_offset(client_pod.spec.node_name)
        t_load_seen = time.time()
        side["load_seen_host"] = t_load_seen
        due = t_load_seen + s["fault_at_s"]
        while time.time() < due:
            time.sleep(min(0.05, max(0.0, due - time.time())))
        victims = self._owned_pods(ctx, target.name)
        side["victims"] = [{"pod": p.metadata.name, "node": p.spec.node_name} for p in victims]
        dep = ctx.kube.apps.read_namespaced_deployment(target.name, ctx.namespace)
        assert_owned(dep.metadata.labels, f"deployment {target.name}")
        replicas = dep.spec.replicas or 1
        t0 = time.time()
        if s["fault"] == "pod-kill":
            for p in victims:
                try:
                    ctx.kube.core.delete_namespaced_pod(p.metadata.name, ctx.namespace,
                                                        grace_period_seconds=s["kill_grace_s"])
                except ApiException as exc:
                    if exc.status != 404:
                        raise
        else:
            ctx.kube.apps.patch_namespaced_deployment_scale(target.name, ctx.namespace, {"spec": {"replicas": 0}})
        t1 = time.time()
        side["fault_host"] = (t0 + t1) / 2
        side["fault_api_call_s"] = round(t1 - t0, 4)
        side.update(self.observe_recovery(ctx, s, target.name, {v["pod"] for v in side["victims"]}, replicas,
                                          side["fault_host"], t_load_seen + s["duration_s"] + 5))
        return side

    def observe_recovery(self, ctx: RunContext, s: dict[str, Any], name: str, victims: set[str], replicas: int,
                         t_fault: float, until: float) -> dict[str, Any]:
        """Poll endpoints and pods (100 ms) until the service is back or the load ends."""
        obs: dict[str, Any] = {"endpoints_empty_after_s": None, "endpoints_restored_after_s": None,
                               "replacement_ready_after_s": None, "restored_replicas_at_s": None}
        restored = s["fault"] == "pod-kill"
        while time.time() < until:
            now = time.time()
            if not restored and now >= t_fault + s["outage_s"]:
                ctx.kube.apps.patch_namespaced_deployment_scale(name, ctx.namespace, {"spec": {"replicas": replicas}})
                obs["restored_replicas_at_s"] = round(time.time() - t_fault, 3)
                restored = True
            try:
                has_ep = ctx.kube.service_has_endpoints(ctx.namespace, name)
                fresh_ready = [p for p in pods_of(ctx, f"{SERVICE_LABEL}={name}")
                               if p.metadata.name not in victims and pod_ready(p)]
            except ApiException:
                time.sleep(0.1)
                continue
            rel = round(now - t_fault, 3)
            if not has_ep and obs["endpoints_empty_after_s"] is None:
                obs["endpoints_empty_after_s"] = rel
            if has_ep and obs["endpoints_empty_after_s"] is not None and obs["endpoints_restored_after_s"] is None:
                obs["endpoints_restored_after_s"] = rel
            if fresh_ready and obs["replacement_ready_after_s"] is None:
                obs["replacement_ready_after_s"] = rel
            if restored and obs["replacement_ready_after_s"] is not None and has_ep:
                break
            time.sleep(0.1)
        return obs

    # -- main ---------------------------------------------------------------------------

    def run(self, ctx: RunContext) -> ScenarioOutcome:
        s = self.settings(ctx)
        deadline = time.monotonic() + ctx.timeout
        d = self.deploy(ctx, s)
        resolve_target(d.nodes, s["target"])  # fail fast before traffic starts
        ctx.artifacts.yaml("rendered-objects.yaml", {"workload_objects": d.objects})
        job = self.client_job(ctx, d, s, f"load-{run_suffix(ctx.run_id)}")
        ctx.artifacts.yaml("load-job.yaml", job)
        res, access, pod, side = self.run_load(ctx, job, deadline, during=lambda p: self.inject(ctx, s, d, p))
        return self.finish(ctx, s, d, res, access, pod, **self.fault_results(ctx, s, access, side))

    def fault_results(self, ctx: RunContext, s: dict[str, Any], access: list[dict[str, Any]],
                      side: dict[str, Any]) -> dict[str, Any]:
        clock = side.get("clock")
        offset, unc = clock if clock else (0.0, None)
        fault_ns = int((side["fault_host"] + offset) * 1e9)
        rec = recovery_analysis(access, fault_ns, s["steady_window_s"])
        load_start_ns = access[0]["timestamp"] if access else None
        base = latency_window(access, None, fault_ns)
        post_ns = fault_ns + int((rec["recovery_time_s"] or 0) * 1e9) if rec.get("recovered") else None
        post = latency_window(access, post_ns, None) if post_ns else {"count": 0, "p50_ms": None, "p99_ms": None}
        ctx.artifacts.csv("fault-timeline.csv", timeline(access, fault_ns))
        ctx.artifacts.json("fault.json", {**side, "recovery": rec, "clock_offset_s": offset,
                                          "clock_uncertainty_s": unc, "baseline": base, "post_recovery": post})
        src = "fortio access log (per-request start timestamps)"
        note_clock = (f"fault time shifted into the load generator clock by {offset:+.4f}s "
                      f"(+/- {unc:.4f}s)" if unc is not None else
                      "node clock offset not measurable on this backend; host clock assumed equal to node clock")
        m: list[Metric] = [
            Metric(name="fault_at_s", value=round((fault_ns - load_start_ns) / 1e9, 4) if load_start_ns else None,
                   unit="s", provenance="measured", source=src + " + host fault time",
                   description=f"{s['fault']} of {side['target']} relative to the first request", reason=None),
            Metric(name="requests_failed_after_fault", value=rec.get("failed_after_fault"), unit="requests",
                   provenance="measured", source=src),
            Metric(name="error_codes_after_fault", value=rec.get("error_codes_after_fault"), unit="count by code",
                   provenance="measured", source=src),
            Metric(name="error_window_s", value=rec.get("error_window_s"), unit="s", provenance="measured",
                   source=src, description="last failed minus first failed request start after the fault"),
        ]
        for key, desc in (("first_error_s", "fault -> first failed request"),
                          ("time_to_first_success_s", "fault -> first success after the first failure"),
                          ("recovery_time_s", "fault -> start of the final all-success streak "
                                              f"(>= {s['steady_window_s']}s long)")):
            v = rec.get(key)
            if v is None:
                why = ("no failures observed" if not rec.get("failed_after_fault") else
                       "not recovered (or not confirmed) before the load ended")
                m.append(unavailable(key, why, "s"))
            else:
                m.append(Metric(name=key, value=v, unit="s", provenance="derived", source=src,
                                description=desc + "; " + note_clock))
        for key in ("endpoints_empty_after_s", "endpoints_restored_after_s", "replacement_ready_after_s"):
            v = side.get(key)
            m.append(Metric(name=key, value=v, unit="s", provenance="measured" if v is not None else "unavailable",
                            source="client-side poll of Endpoints/Pods every 100 ms (host clock)",
                            reason=None if v is not None else "not observed before the load ended"))
        for label, w in (("baseline", base), ("post_recovery", post)):
            for q in ("p50_ms", "p99_ms"):
                if w[q] is None:
                    m.append(unavailable(f"{label}_latency_{q}", "no successful requests in window", "ms"))
                else:
                    m.append(Metric(name=f"{label}_latency_{q}", value=w[q], unit="ms", provenance="derived",
                                    source=src, samples=w["count"],
                                    description="nearest-rank percentile of successful requests"))
        notes = [f"fault: {s['fault']} of call-graph node {side['target']} ({len(side.get('victims', []))} pod(s)) "
                 f"at T={s['fault_at_s']}s after load start; " + note_clock]
        return {"extra_metrics": m, "notes": notes, "details": {"fault": side, "recovery": rec}}
