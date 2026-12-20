"""Batch arrival scenario: replay a seeded job arrival sequence through a scheduling stack and
observe admission, placement and (simulated or real) completion via the Kubernetes API.

Outcome taxonomy (never a fabricated success):
  succeeded   the scenario's completion condition was met (or a stall the scenario declares expected)
  incomplete  observation stopped because nothing progressed for ``stall_s`` (jobs still pending)
  failed      at least one job failed, or an error occurred
  timeout     the scenario timeout elapsed first
"""

from __future__ import annotations

import logging
import threading
from concurrent.futures import ThreadPoolExecutor
from typing import Any

from kubernetes.client.rest import ApiException

from ..config import Capability
from ..errors import CapabilityError, ConfigError
from ..observe.clock import now
from ..observe.collectors import node_inventory
from ..observe.metrics import Metric, distribution
from ..observe.pods import PodObserver
from ..observe.scheduling import by_job, compute, job_done_time, job_start_time, samples_rows
from ..safety import OWNED_LABELS, RUN_LABEL
from ..scheduling.base import RenderContext
from ..workloads.model import BatchWorkload
from .base import RunContext, ScenarioOutcome, ScenarioRunner, register_runner

log = logging.getLogger("kuberep.scenarios.batch")

SUBMIT_WORKERS = 8
RUNNING_GRACE_S = 10.0


def build_workload(ctx: RunContext) -> BatchWorkload:
    p = ctx.params
    seed = ctx.seed if ctx.seed is not None else int(p.get("seed") or 0)
    if ctx.workload_source == "trace":
        if not ctx.trace:
            raise ConfigError("workload source 'trace' requires a trace name")
        from ..traces import load_workload

        return load_workload(ctx.trace, params=p, seed=seed)
    if ctx.workload_source == "file":
        import json
        from pathlib import Path

        if not ctx.workload_file:
            raise ConfigError("workload source 'file' requires workload.file (a BatchWorkload JSON file)")
        path = Path(ctx.workload_file)
        if not path.exists():
            raise ConfigError(f"workload file not found: {path.name}")
        return BatchWorkload.model_validate(json.loads(path.read_text()))
    if ctx.workload_source != "synthetic":
        raise ConfigError(f"batch scenarios need a workload; source '{ctx.workload_source}' provides none")
    from ..workloads.synthetic import generate

    return generate(
        jobs=int(p.get("jobs", 10)),
        seed=seed,
        arrival_pattern=str(p.get("arrival_pattern", "poisson")),
        interval_s=float(p.get("interval_s", 1.0)),
        bursts=int(p.get("bursts", 2)),
        burst_gap_s=float(p.get("burst_gap_s", 10.0)),
        classes=p.get("classes"),
        name=ctx.scenario.metadata.name,
        gang=bool(p.get("gang", False)),
    )


def ensure_priority_classes(ctx: RunContext, wl: BatchWorkload) -> dict[int, str]:
    values = sorted({j.priority for j in wl.jobs if j.priority is not None})
    out = {}
    for v in values:
        name = f"kuberep-priority-{v}"
        body = {"apiVersion": "scheduling.k8s.io/v1", "kind": "PriorityClass",
                "metadata": {"name": name, "labels": dict(OWNED_LABELS)}, "value": int(v),
                "globalDefault": False, "preemptionPolicy": "PreemptLowerPriority"}
        ctx.kube.apply_objects([body])
        out[v] = name
    return out


class Submitter:
    """Creates rendered objects through the API (no subprocess per job) with a small worker pool,
    recording the client time immediately before each request and the planned-vs-actual lag."""

    def __init__(self, ctx: RunContext) -> None:
        from kubernetes.dynamic import DynamicClient

        self.ctx = ctx
        self.dyn = DynamicClient(ctx.kube.api_client)
        self._resources: dict[tuple[str, str], Any] = {}
        self.submits: dict[str, float] = {}
        self.acks: dict[str, float] = {}
        self.lags: list[float] = []
        self.errors: list[str] = []
        self.lock = threading.Lock()

    def resolve(self, objects: list[dict[str, Any]]) -> None:
        for o in objects:
            key = (o["apiVersion"], o["kind"])
            if key not in self._resources:
                self._resources[key] = self.dyn.resources.get(api_version=key[0], kind=key[1])

    def submit(self, job_id: str, objects: list[dict[str, Any]], planned: float) -> None:
        t_send = now()
        try:
            for o in objects:
                res = self._resources[(o["apiVersion"], o["kind"])]
                res.create(body=o, namespace=o["metadata"].get("namespace") if res.namespaced else None)
        except Exception as exc:  # noqa: BLE001 - recorded; the job is reported not submitted
            with self.lock:
                self.errors.append(f"{job_id}: {type(exc).__name__}: {str(exc)[:300]}")
            return
        t_ack = now()
        with self.lock:
            self.submits[job_id] = t_send
            self.acks[job_id] = t_ack
            self.lags.append(t_send - planned)


@register_runner
class BatchRunner(ScenarioRunner):
    TYPE = "batch"

    def run(self, ctx: RunContext) -> ScenarioOutcome:
        p = ctx.params
        stack = ctx.stack
        if stack is None:
            raise ConfigError("batch scenarios need a scheduling stack")
        target = str(p.get("target", "virtual"))
        if target not in ("virtual", "real"):
            raise ConfigError("parameter 'target' must be 'virtual' or 'real'")
        need = Capability.VIRTUAL_NODES if target == "virtual" else Capability.REAL_CONTAINERS
        if need not in ctx.capabilities:
            raise CapabilityError(f"target={target} needs capability '{need.value}', not provided by this backend")
        time_scale = float(p.get("time_scale", 1.0))
        stall_s = float(p.get("stall_s", 30))
        stall_ok = bool(p.get("stall_ok", False))
        complete_on = str(p.get("complete_on", "completed"))

        wl = build_workload(ctx)
        pod_jobs = [j.id for j in wl.jobs if j.object == "pod"]
        if pod_jobs and not stack.POD_OBJECTS:
            raise ConfigError(f"stack '{stack.NAME}' cannot run bare pods (object 'pod'), e.g. job {pod_jobs[0]}",
                              hint="use the default stack, or object 'job'")
        ctx.artifacts.text("workload.jsonl", wl.to_jsonl())
        ctx.artifacts.json("workload-meta.json", {**wl.model_dump(mode="json", exclude={"jobs"}),
                                                  "checksum": wl.checksum(), "totals": wl.totals()})
        rctx = RenderContext(namespace=ctx.namespace, run_id=ctx.run_id, target=target,
                             run_suffix=ctx.run_id.rsplit("-", 1)[-1])
        rctx.priority_classes = ensure_priority_classes(ctx, wl)
        stack_objs = stack.setup(ctx.kube, rctx, ctx.topology)
        notes: list[str] = []
        if target == "real" and any(j.usage for j in wl.jobs):
            notes.append("usage profiles ignored: they drive KWOK's synthetic usage on virtual nodes only")
        renders = []
        for job in wl.jobs:
            r = stack.render(job, rctx)
            renders.append((job, r))
            notes += r.semantic_notes
        ctx.artifacts.yaml("rendered-objects.yaml", {
            "stack_objects": stack_objs, "workload_objects": [o for _, r in renders for o in r.objects]})
        run_objects = {o["metadata"]["name"] for _, r in renders for o in r.objects}

        submitter = Submitter(ctx)
        submitter.resolve([o for _, r in renders for o in r.objects])
        observer = PodObserver(ctx.kube, ctx.namespace, f"{RUN_LABEL}={ctx.run_id}").start()
        samples: list[tuple[float, list]] = []
        stop_sampling = threading.Event()

        def sampler() -> None:
            while not stop_sampling.wait(1.0):
                samples.append((now(), observer.snapshot()))

        st = threading.Thread(target=sampler, daemon=True)
        st.start()
        status, error = "succeeded", None
        t0 = now()
        deadline = t0 + ctx.timeout
        pool = ThreadPoolExecutor(max_workers=SUBMIT_WORKERS, thread_name_prefix="kuberep-submit")
        try:
            for job, r in renders:
                planned = t0 + job.arrival_s * time_scale
                while now() < planned:
                    if now() > deadline:
                        raise TimeoutError("timeout during submission")
                    stop_sampling.wait(min(0.02, max(0.0, planned - now())))
                pool.submit(submitter.submit, job.id, r.objects, planned)
            pool.shutdown(wait=True)
            if submitter.errors:
                notes += submitter.errors[:10]
            durations = {j.id: j.duration_s for j in wl.jobs}
            last_change, last_sig = now(), None
            while True:
                pods = observer.snapshot()
                groups = by_job(pods)
                done = failed = 0
                busy_until = 0.0
                for job in wl.jobs:
                    if job.id not in submitter.submits:
                        done += 1  # could not be submitted; reported separately
                        continue
                    ps = groups.get(job.id, [])
                    if any(x.phase == "Failed" and not x.preempted for x in ps):
                        failed += 1
                        done += 1
                        continue
                    ok = job_start_time(job, ps) if complete_on == "placed" else job_done_time(job, ps)
                    done += bool(ok)
                    for x in ps if complete_on == "completed" else []:  # running pods due to finish = progress
                        if x.active and (x.seen_running or x.seen_bound):
                            busy_until = max(busy_until, (x.seen_running or x.seen_bound) + durations[job.id])
                if done == len(wl.jobs):
                    break
                sig = tuple(sorted((x.name, x.node, x.phase, x.seen_deleted is None) for x in pods))
                if sig != last_sig or now() < busy_until + RUNNING_GRACE_S:
                    last_sig, last_change = sig, now()
                elif now() - last_change > stall_s:
                    remaining = len(wl.jobs) - done
                    if stall_ok:
                        notes.append(f"stopped after {stall_s:.0f}s without progress with {remaining} job(s) not "
                                     f"{complete_on}; accepted: this scenario expects unschedulable demand")
                    else:
                        status = "incomplete"
                        error = (f"no progress for {stall_s:.0f}s with {remaining} job(s) not {complete_on} "
                                 "(see jobs.csv / unschedulable_reasons)")
                    break
                if now() > deadline:
                    raise TimeoutError(f"{len(wl.jobs) - done} job(s) not {complete_on}")
                stop_sampling.wait(0.5)
            if failed and status == "succeeded":
                status, error = "failed", f"{failed} job(s) failed (non-preemption pod failure)"
            if submitter.errors and status == "succeeded":
                status, error = "failed", f"{len(submitter.errors)} job(s) could not be submitted"
        except TimeoutError as exc:
            status, error = "timeout", f"scenario timed out after {ctx.timeout:.0f}s: {exc}"
        finally:
            pool.shutdown(wait=True, cancel_futures=True)
            stop_sampling.set()
            st.join(timeout=5)
            observer.stop()
        end_ts = now()
        samples.append((end_ts, observer.snapshot()))  # final state, also for runs shorter than one interval

        pods = observer.snapshot()
        try:
            job_times = stack.job_times(ctx.kube, rctx)
        except ApiException as exc:
            job_times = {}
            notes.append(f"could not read stack admission state: {exc.status}")
        nodes = node_inventory(ctx)
        metrics, rows = compute(wl, submitter.submits, pods, job_times, nodes, target,
                                stack_has_admission=bool(stack.LAYERS.get("admission")), samples=samples,
                                end_ts=end_ts)
        metrics.append(Metric(name="submission_lag_s", value=distribution(submitter.lags), unit="s",
                              provenance="measured", source="client clock (actual send - planned arrival)",
                              samples=len(submitter.lags),
                              description="arrival schedule fidelity; large values mean the schedule was not honoured"))
        if observer.errors or observer.relists:
            notes.append(f"pod watch had {len(observer.errors)} error(s) and {observer.relists} relist(s); "
                         "transitions during gaps were observed via LIST (excluded from latency)")
            notes += observer.errors[:5]
        ctx.artifacts.jsonl("pods.jsonl", [x.as_dict() for x in pods])
        ctx.artifacts.csv("jobs.csv", rows)
        ctx.artifacts.json("nodes.json", nodes)
        ctx.artifacts.jsonl("samples.jsonl", samples_rows(samples, nodes, wl, submitter.submits))
        run_objects |= {x.name for x in pods}
        limitations = []
        if target == "virtual":
            limitations.append("Pods ran on KWOK virtual nodes: no containers executed; completion times are "
                               "simulated from declared durations; GPU figures are allocations, not utilization.")
        return ScenarioOutcome(
            status=status,
            metrics=metrics,
            semantic_notes=sorted(set(notes)) + stack.SEMANTICS,
            limitations=limitations,
            inputs={"seed": wl.seed, "workload_checksum": wl.checksum(), "generator": wl.generator,
                    "workload_totals": wl.totals(), "target": target, "time_scale": time_scale,
                    "workload_provenance": wl.provenance},
            error=error,
            details={"jobs": rows, "run_objects": sorted(run_objects)},
        )

    def cleanup(self, ctx: RunContext) -> dict[str, Any]:
        info = super().cleanup(ctx)
        if ctx.stack is not None:
            ctx.stack.teardown(ctx.kube, RenderContext(namespace=ctx.namespace, run_id=ctx.run_id))
        return info
