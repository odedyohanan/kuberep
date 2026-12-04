"""Batch arrival scenario: replay a seeded job arrival sequence through a scheduling stack and
observe admission, placement and (simulated or real) completion via the Kubernetes API."""

from __future__ import annotations

import logging
import threading
import time
from typing import Any

from kubernetes.client.rest import ApiException

from ..errors import ConfigError
from ..observe.events import collect_events
from ..observe.metrics import Metric
from ..observe.pods import PodObserver
from ..observe.scheduling import compute
from ..safety import OWNED_LABELS, RUN_LABEL
from ..scheduling.base import RenderContext
from ..topology import GPU_MODEL_LABEL, POOL_LABEL
from ..workloads.model import BatchWorkload
from .base import RunContext, ScenarioOutcome, ScenarioRunner, register_runner

log = logging.getLogger("kuberep.scenarios.batch")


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

        path = Path(str(p.get("file") or ""))
        if not path.exists():
            raise ConfigError(f"workload file not found: {path}")
        return BatchWorkload.model_validate(json.loads(path.read_text()))
    from ..workloads.synthetic import generate

    classes = p.get("classes")
    return generate(
        jobs=int(p.get("jobs", 10)),
        seed=seed,
        arrival_pattern=str(p.get("arrival_pattern", "poisson")),
        interval_s=float(p.get("interval_s", 1.0)),
        bursts=int(p.get("bursts", 2)),
        burst_gap_s=float(p.get("burst_gap_s", 10.0)),
        classes=classes,
        name=ctx.scenario.metadata.name,
        gang=bool(p.get("gang", False)),
    )


def node_inventory(ctx: RunContext) -> list[dict[str, Any]]:
    out = []
    for n in ctx.kube.nodes():
        labels = n.metadata.labels or {}
        alloc = n.status.allocatable or {}
        pool = next((p for p in ctx.topology.pools if p.name == labels.get(POOL_LABEL)), None)
        gres = pool.gpu_resource if pool else "nvidia.com/gpu"
        out.append(
            {
                "name": n.metadata.name,
                "pool": labels.get(POOL_LABEL, "unknown"),
                "kind": labels.get("kuberep.dev/node-kind", "unknown"),
                "gpu_model": labels.get(GPU_MODEL_LABEL),
                "gpu_resource": gres,
                "gpus": int(float(alloc.get(gres, "0") or 0)),
                "allocatable": dict(alloc),
            }
        )
    return out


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
        time_scale = float(p.get("time_scale", 1.0))
        stall_s = float(p.get("stall_s", 30))
        complete_on = str(p.get("complete_on", "completed"))

        wl = build_workload(ctx)
        ctx.artifacts.text("workload.jsonl", wl.to_jsonl())
        ctx.artifacts.json("workload-meta.json", {**wl.model_dump(mode="json", exclude={"jobs"}),
                                                  "checksum": wl.checksum(), "totals": wl.totals()})
        rctx = RenderContext(namespace=ctx.namespace, run_id=ctx.run_id, target=target)
        rctx.priority_classes = ensure_priority_classes(ctx, wl)
        stack_objs = stack.setup(ctx.kube, rctx, ctx.topology)
        rendered_all: list[dict[str, Any]] = []
        notes: list[str] = []
        renders = []
        for job in wl.jobs:
            r = stack.render(job, rctx)
            renders.append((job, r))
            rendered_all += r.objects
            notes += r.semantic_notes
        ctx.artifacts.yaml("rendered-objects.yaml", {"stack_objects": stack_objs, "workload_objects": rendered_all})

        observer = PodObserver(ctx.kube, ctx.namespace, f"{RUN_LABEL}={ctx.run_id}").start()
        samples: list[tuple[float, list]] = []
        stop_sampling = threading.Event()

        def sampler() -> None:
            while not stop_sampling.wait(1.0):
                samples.append((time.time(), observer.snapshot()))

        st = threading.Thread(target=sampler, daemon=True)
        st.start()
        submits: dict[str, float] = {}
        status, error = "succeeded", None
        t0 = time.monotonic()
        deadline = t0 + ctx.timeout
        try:
            for job, r in renders:
                due = t0 + job.arrival_s * time_scale
                while time.monotonic() < due:
                    if time.monotonic() > deadline:
                        raise TimeoutError("timeout during submission")
                    time.sleep(min(0.05, due - time.monotonic()) if due > time.monotonic() else 0)
                ctx.kube.apply_objects(r.objects)
                submits[job.id] = time.time()
            # wait for completion condition, or stall
            last_change, last_sig = time.monotonic(), None
            while True:
                pods = observer.snapshot()
                by_job: dict[str, list] = {}
                for pod in pods:
                    by_job.setdefault(pod.job or "", []).append(pod)
                done = 0
                for job in wl.jobs:
                    ps = by_job.get(job.id, [])
                    if complete_on == "placed":
                        ok = sum(1 for x in ps if x.node) >= job.replicas
                    else:
                        ok = sum(1 for x in ps if x.phase == "Succeeded") >= job.replicas
                    done += ok
                if done == len(wl.jobs):
                    break
                sig = tuple(sorted((x.name, x.node, x.phase) for x in pods))
                if sig != last_sig:
                    last_sig, last_change = sig, time.monotonic()
                elif time.monotonic() - last_change > stall_s:
                    notes.append(f"stalled: no pod state change for {stall_s:.0f}s with "
                                 f"{len(wl.jobs) - done} job(s) not {complete_on}; stopping observation")
                    break
                if time.monotonic() > deadline:
                    raise TimeoutError(f"{len(wl.jobs) - done} job(s) not {complete_on}")
                time.sleep(0.5)
        except TimeoutError as exc:
            status, error = "timeout", f"scenario timed out after {ctx.timeout:.0f}s: {exc}"
        finally:
            stop_sampling.set()
            st.join(timeout=5)
            observer.stop()

        pods = observer.snapshot()
        try:
            job_times = stack.job_times(ctx.kube, rctx)
        except ApiException as exc:
            job_times = {}
            notes.append(f"could not read stack admission state: {exc.status}")
        nodes = node_inventory(ctx)
        metrics, rows = compute(wl, submits, pods, job_times, nodes, target,
                                stack_has_admission=bool(stack.LAYERS.get("admission")), samples=samples)
        if observer.errors:
            notes += observer.errors[:5]
        events = collect_events(ctx.kube, ctx.namespace)
        ctx.artifacts.jsonl("events.jsonl", events)
        ctx.artifacts.jsonl("pods.jsonl", [x.as_dict() for x in pods])
        ctx.artifacts.csv("jobs.csv", rows)
        ctx.artifacts.json("nodes.json", nodes)
        metrics.append(Metric(name="kubernetes_events", value=len(events), unit="events", provenance="measured",
                              source="events.k8s.io/v1"))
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
            details={"jobs": rows},
        )

    def cleanup(self, ctx: RunContext) -> None:
        super().cleanup(ctx)
        if ctx.stack is not None:
            ctx.stack.teardown(ctx.kube, RenderContext(namespace=ctx.namespace, run_id=ctx.run_id))
