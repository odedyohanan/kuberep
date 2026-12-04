"""Kueue stack: Kueue admission + ClusterQueue/LocalQueue + kube-scheduler + batch/v1 Job controller.

Stack objects (``setup``), all ``kueue.x-k8s.io/v1beta2`` (v0.21.0 serves nothing else), labelled
``kuberep.dev/owned-by=kuberep`` + ``kuberep.dev/run=<id>``:
  * one ``ResourceFlavor`` per *virtual node pool* (``nodeLabels: {kuberep.dev/pool: <pool>}``) -
    on GPU topologies this is one flavor per GPU model / node shape;
  * one ``ClusterQueue`` with a single resource group covering cpu, memory and every GPU resource in
    the topology; each flavor's ``nominalQuota`` = that pool's advertised capacity x node count, so
    Kueue's quota equals the virtual fleet's capacity (no artificial quota limit);
  * one ``LocalQueue`` in the workload namespace.

Flavor order (= Kueue's flavor preference): CPU-only pools first, then GPU pools by ascending GPU
count per node, so CPU jobs do not consume GPU-node quota while CPU pools still have room.

Rendering: plain ``batch/v1`` Job with label ``kueue.x-k8s.io/queue-name`` and ``suspend: true``; Kueue
un-suspends it on admission and injects the flavor's node labels into the pod template.
"""

from __future__ import annotations

import hashlib
import logging
import threading
import time
from collections import defaultdict
from datetime import UTC, datetime
from typing import Any

from kubernetes import watch
from kubernetes.client.rest import ApiException
from kubernetes.utils.quantity import parse_quantity

from ..errors import ConfigError
from ..kube import Kube
from ..observe.clock import now
from ..safety import EXPERIMENT_SELECTOR, OWNED_LABELS, RUN_LABEL
from ..topology import POOL_LABEL
from ..workloads.model import Job
from . import register
from .base import JOB_LABEL, JobTimes, RenderContext, Rendered, SchedulingStack

log = logging.getLogger(__name__)
GROUP = "kueue.x-k8s.io"
VERSION = "v1beta2"
QUEUE_LABEL = "kueue.x-k8s.io/queue-name"
LOCAL_QUEUE = "kuberep"


def run_suffix(run_id: str) -> str:
    return hashlib.sha256(run_id.encode()).hexdigest()[:10]


def _fmt_quantity(value: float, resource: str) -> str:
    if resource == "memory":
        mi = int(value // (1024 ** 2))
        return f"{mi // 1024}Gi" if mi % 1024 == 0 else f"{mi}Mi"
    if resource == "cpu":
        milli = int(round(value * 1000))
        return str(milli // 1000) if milli % 1000 == 0 else f"{milli}m"
    return str(int(value))


def cluster_queue_spec(
    topology: Any, suffix: str, reserved: dict[str, dict[str, float]] | None = None
) -> tuple[list[dict[str, Any]], dict[str, Any], list[str]]:
    """Return (resource flavors, ClusterQueue spec, covered resources) derived from the topology.

    ``reserved`` maps pool -> resource -> amount already requested on that pool's nodes by pods that
    are not experiment workloads (e.g. kindnet/kube-proxy DaemonSet pods that also land on KWOK
    nodes). It is subtracted so Kueue's quota equals what kube-scheduler can actually place;
    otherwise Kueue would admit jobs whose pods then stay Pending.
    Real (kind) pools are not covered: their capacity is host capacity, not an experiment quantity;
    a real-only topology gets one unconstrained flavor.
    """
    reserved = reserved or {}
    pools = [p for p in topology.pools if p.kind == "virtual" and p.count > 0]
    gpu_resources = sorted({p.gpu_resource for p in pools if p.gpus})
    extended = sorted({r for p in pools for r in p.extended_resources})
    covered = ["cpu", "memory", *gpu_resources, *extended]
    pools = sorted(pools, key=lambda p: (p.gpus > 0, p.gpus, p.name))
    flavors: list[dict[str, Any]] = []
    fl_specs: list[dict[str, Any]] = []
    for p in pools:
        fname = f"kuberep-{suffix}-{p.name}"[:63]
        flavors.append({"name": fname, "pool": p.name, "nodeLabels": {POOL_LABEL: p.name}})
        totals: dict[str, float] = defaultdict(float)
        totals["cpu"] = float(parse_quantity(p.cpu)) * p.count
        totals["memory"] = float(parse_quantity(p.memory)) * p.count
        if p.gpus:
            totals[p.gpu_resource] = float(p.gpus * p.count)
        for r, v in p.extended_resources.items():
            totals[r] = float(parse_quantity(v)) * p.count
        for r, v in reserved.get(p.name, {}).items():
            if r in totals:
                totals[r] = max(0.0, totals[r] - v)
        fl_specs.append({
            "name": fname,
            "resources": [{"name": r, "nominalQuota": _fmt_quantity(totals.get(r, 0.0), r)} for r in covered],
        })
    if not pools:
        fname = f"kuberep-{suffix}-default"
        flavors.append({"name": fname, "pool": None, "nodeLabels": {}})
        fl_specs.append({"name": fname, "resources": [{"name": "cpu", "nominalQuota": "1000"},
                                                      {"name": "memory", "nominalQuota": "4096Gi"}]})
    spec = {
        "namespaceSelector": {},
        "queueingStrategy": "BestEffortFIFO",
        "resourceGroups": [{"coveredResources": covered, "flavors": fl_specs}],
    }
    return flavors, spec, covered


def _owner_job(wl: dict[str, Any]) -> str | None:
    for o in wl.get("metadata", {}).get("ownerReferences", []) or []:
        if o.get("kind") == "Job" and str(o.get("apiVersion", "")).startswith("batch/"):
            return o.get("name")
    return None


def _admitted_cond(wl: dict[str, Any]) -> dict[str, Any] | None:
    return next((c for c in (wl.get("status") or {}).get("conditions", []) or []
                 if c.get("type") == "Admitted" and c.get("status") == "True"), None)


class WorkloadWatcher:
    """Records the local wall-clock time each Job's Workload is first *observed* Admitted.

    Same method as the pod observer (ADR 0004): millisecond resolution, includes watch delivery
    delay, unlike the 1 s-truncated ``lastTransitionTime``.
    """

    def __init__(self, kube: Kube, namespace: str) -> None:
        self.kube, self.namespace = kube, namespace
        self.admitted: dict[str, float] = {}
        self.errors: list[str] = []
        self.via: dict[str, str] = {}  # job -> "watch" (event time) | "list" (seen on a relist: upper bound)
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, name="kuberep-kueue-watch", daemon=True)

    def start(self) -> WorkloadWatcher:
        self._thread.start()
        return self

    def stop(self) -> None:
        self._stop.set()
        self._thread.join(timeout=10)

    def _see(self, wl: dict[str, Any], ts: float, via: str = "watch") -> None:
        job = _owner_job(wl)
        if job and job not in self.admitted and _admitted_cond(wl):
            self.admitted[job] = ts
            self.via[job] = via

    def _run(self) -> None:
        rv: str | None = None
        while not self._stop.is_set():
            try:
                if rv is None:
                    lst = self.kube.custom.list_namespaced_custom_object(GROUP, VERSION, self.namespace, "workloads")
                    ts = now()
                    for wl in lst.get("items", []):
                        self._see(wl, ts, via="list")
                    rv = lst["metadata"]["resourceVersion"]
                w = watch.Watch()
                for ev in w.stream(self.kube.custom.list_namespaced_custom_object, GROUP, VERSION, self.namespace,
                                   "workloads", resource_version=rv, timeout_seconds=5):
                    ts = now()  # same clock domain as submit times (kuberep.observe.clock)
                    obj = ev["object"]
                    rv = (obj.get("metadata") or {}).get("resourceVersion", rv)
                    if ev["type"] in ("ADDED", "MODIFIED"):
                        self._see(obj, ts)
                    if self._stop.is_set():
                        w.stop()
                        break
            except ApiException as exc:
                if exc.status == 410:
                    rv = None
                    continue
                self.errors.append(f"workload watch error {exc.status}")
                time.sleep(1)
            except Exception as exc:  # noqa: BLE001 - keep observing
                self.errors.append(f"workload watch error: {exc!r}"[:200])
                rv = None
                time.sleep(1)


class KueueStack(SchedulingStack):
    NAME = "kueue"
    DESCRIPTION = "Kueue admission/quota (ClusterQueue + LocalQueue) on top of kube-scheduler and batch/v1 Jobs"
    COMPONENTS = ["kueue"]
    LAYERS = {
        "admission": "Kueue (Workload admission against ClusterQueue quota)",
        "queue_manager": "Kueue ClusterQueue (BestEffortFIFO) + LocalQueue",
        "pod_scheduler": "kube-scheduler",
        "job_controller": "batch/v1 Job controller (Job created suspended, un-suspended on admission)",
    }
    SEMANTICS = [
        "Admission, not scheduling: Kueue admits a whole job when ClusterQueue quota (sum of the virtual "
        "pools' advertised capacity, per ResourceFlavor) is available; kube-scheduler then binds the pods.",
        "Quota is all-or-nothing per job, but this is NOT gang scheduling: admitted pods may still be placed "
        "partially if no node fits (waitForPodsReady is disabled, upstream default).",
        "Flavors: one ResourceFlavor per virtual pool; Kueue picks the first flavor with free quota and pins "
        "the job's pods to that pool via nodeSelector, so all pods of a job land in one pool.",
        "Quota is aggregate per pool (advertised capacity minus DaemonSet requests on those nodes): it ignores "
        "per-node fragmentation, so an admitted job can still have pods Pending until nodes free up.",
        "Jobs are created suspended; the job controller creates pods only after admission, so queue wait "
        "includes admission wait. Admission time = first client-side observation of the Workload's Admitted "
        "condition (falls back to its 1 s-resolution lastTransitionTime).",
        "Pending demand: a job waiting for admission is a suspended Job with NO pods, so pod-level pending "
        "counts (unschedulable reasons, stranded GPUs vs pending pods) see zero demand from it; use the "
        "per-job pending/admission metrics for cross-stack comparisons.",
        "Priority: Workload priority comes from the pod PriorityClass and orders the queue; preemption is "
        "disabled (ClusterQueue default withinClusterQueue: Never). Like the default stack, pods disrupted "
        "by kube-scheduler preemption (DisruptionTarget) are replaced, not counted as Job failures.",
    ]

    # ------------------------------------------------------------------ stack objects

    def build_objects(self, ctx: RenderContext, topology: Any,
                      reserved: dict[str, dict[str, float]] | None = None) -> list[dict[str, Any]]:
        suffix = run_suffix(ctx.run_id)
        labels = {**OWNED_LABELS, RUN_LABEL: ctx.run_id}
        flavors, cq_spec, _ = cluster_queue_spec(topology, suffix, reserved)
        cq_name = f"kuberep-{suffix}"
        objs: list[dict[str, Any]] = []
        for f in flavors:
            spec = {"nodeLabels": f["nodeLabels"]} if f["nodeLabels"] else {}
            objs.append({"apiVersion": f"{GROUP}/{VERSION}", "kind": "ResourceFlavor",
                         "metadata": {"name": f["name"], "labels": dict(labels)}, "spec": spec})
        objs.append({"apiVersion": f"{GROUP}/{VERSION}", "kind": "ClusterQueue",
                     "metadata": {"name": cq_name, "labels": dict(labels)}, "spec": cq_spec})
        objs.append({"apiVersion": f"{GROUP}/{VERSION}", "kind": "LocalQueue",
                     "metadata": {"name": LOCAL_QUEUE, "namespace": ctx.namespace, "labels": dict(labels)},
                     "spec": {"clusterQueue": cq_name}})
        return objs

    def setup(self, kube: Kube, ctx: RenderContext, topology: Any) -> list[dict[str, Any]]:
        objs = self.build_objects(ctx, topology, reserved_by_pool(kube, ctx.namespace))
        self._flavors_virtual = any(p.kind == "virtual" and p.count > 0 for p in topology.pools)
        kube.apply_objects(objs)
        cq = next(o for o in objs if o["kind"] == "ClusterQueue")["metadata"]["name"]
        kube.wait_for(f"ClusterQueue {cq} Active", lambda: _cq_active(kube, cq), timeout=60, interval=0.5)
        kube.wait_for(f"LocalQueue {LOCAL_QUEUE} Active",
                      lambda: _lq_active(kube, ctx.namespace, LOCAL_QUEUE), timeout=60, interval=0.5)
        ctx.queue = LOCAL_QUEUE
        self._watcher = WorkloadWatcher(kube, ctx.namespace).start()
        return objs

    def teardown(self, kube: Kube, ctx: RenderContext) -> None:
        """Delete in Kueue's documented order while the controller is running (finalizers):
        Jobs -> Workloads -> LocalQueues -> ClusterQueues -> ResourceFlavors."""
        self._stop_watcher()
        if not _api_present(kube):
            return
        sel = EXPERIMENT_SELECTOR if ctx.run_id == "*" else f"{RUN_LABEL}={ctx.run_id}"
        ns_args = ["-A"] if ctx.run_id == "*" else ["-n", ctx.namespace]
        kube.kubectl("delete", "jobs.batch", *ns_args, "-l", sel, "--ignore-not-found", "--wait=true",
                     "--cascade=foreground", "--timeout=120s", check=False, timeout=180)
        if ctx.run_id != "*":  # workloads carry no KubeREP labels: delete those in the namespace
            kube.kubectl("delete", f"workloads.{GROUP}", "-n", ctx.namespace, "--all", "--ignore-not-found",
                         "--wait=true", "--timeout=60s", check=False, timeout=120)
        for kind in ("localqueues", "clusterqueues", "resourceflavors"):
            args = ns_args if kind == "localqueues" else []
            kube.kubectl("delete", f"{kind}.{GROUP}", *args, "-l", sel, "--ignore-not-found", "--wait=true",
                         "--timeout=60s", check=False, timeout=120)

    # ------------------------------------------------------------------ rendering

    def render(self, job: Job, ctx: RenderContext) -> Rendered:
        if ctx.target == "real" and getattr(self, "_flavors_virtual", False):
            # Flavors pin admitted pods to virtual pools; real-target pods could never schedule (K-CODE-06).
            raise ConfigError("the kueue stack supports target=virtual only on topologies with virtual pools",
                              hint="use target=virtual, or a real-only topology (one unconstrained flavor)")
        notes: list[str] = []
        queue = ctx.queue or LOCAL_QUEUE
        if job.queue and job.queue != queue:
            notes.append(f"{job.id}: queue '{job.queue}' mapped to the run's LocalQueue '{queue}'")
        if job.min_available and job.min_available > 1:
            notes.append(f"{job.id}: min_available={job.min_available} enforced only as all-or-nothing quota "
                         "admission, not gang pod placement")
        labels = {**self.labels(job, ctx), QUEUE_LABEL: queue}
        obj = {
            "apiVersion": "batch/v1",
            "kind": "Job",
            "metadata": {"name": self.object_name(job, ctx), "namespace": ctx.namespace, "labels": labels},
            "spec": {
                "suspend": True,
                # same as the default stack: a pod disrupted by preemption/eviction is replaced instead of
                # failing the Job (backoffLimit 0 still fails it on a genuine pod failure)
                "podFailurePolicy": {"rules": [{"action": "Ignore",
                                                "onPodConditions": [{"type": "DisruptionTarget"}]}]},
                "parallelism": job.replicas,
                "completions": job.replicas,
                "backoffLimit": 0,
                "template": self.pod_template(job, ctx),
            },
        }
        return Rendered([obj], notes)

    # ------------------------------------------------------------------ observation

    def job_times(self, kube: Kube, ctx: RenderContext) -> dict[str, JobTimes]:
        """Admission time per job.

        Primary: client-side watch time at which the Workload was first observed ``Admitted``
        (ms resolution). Fallback (watch missed it): the ``Admitted`` condition's lastTransitionTime,
        which is truncated to whole seconds and can therefore precede the client-side submit time.
        """
        watcher = self._stop_watcher()
        # Kubernetes object name -> canonical job id (the kuberep.dev/job label)
        sel = f"{RUN_LABEL}={ctx.run_id}"
        jobs = kube.batch.list_namespaced_job(ctx.namespace, label_selector=sel).items
        canon = {j.metadata.name: (j.metadata.labels or {}).get(JOB_LABEL, j.metadata.name) for j in jobs}
        seen = {canon.get(k, k): v for k, v in (watcher.admitted if watcher else {}).items()}
        via = {canon.get(k, k): v for k, v in (getattr(watcher, "via", {}) if watcher else {}).items()}
        if watcher and getattr(watcher, "errors", None):
            log.warning("Kueue workload watch had %d error(s), e.g. %s", len(watcher.errors), watcher.errors[0])
        out: dict[str, JobTimes] = {}
        items = kube.custom.list_namespaced_custom_object(GROUP, VERSION, ctx.namespace, "workloads")["items"]
        server: dict[str, float | None] = {}
        for wl in items:
            name = _owner_job(wl)
            if name is not None and name in canon:
                server[canon[name]] = _parse_ts((_admitted_cond(wl) or {}).get("lastTransitionTime"))
        for job in set(server) | set(seen):
            if job in seen:
                src = LIST_SOURCE if via.get(job) == "list" else WATCH_SOURCE
                out[job] = _job_times(seen[job], src, server.get(job))
            elif server.get(job) is not None:
                out[job] = _job_times(server[job], SERVER_SOURCE, server[job])
        return out

    def _stop_watcher(self) -> WorkloadWatcher | None:
        watcher = getattr(self, "_watcher", None)
        if watcher is not None:
            watcher.stop()
            self._watcher = None
        return watcher


def reserved_by_pool(kube: Kube, workload_namespace: str) -> dict[str, dict[str, float]]:
    """Requests of non-workload pods (DaemonSets etc.) bound to each pool's nodes, right now."""
    node_pool = {n.metadata.name: (n.metadata.labels or {}).get(POOL_LABEL) for n in kube.nodes()}
    out: dict[str, dict[str, float]] = defaultdict(lambda: defaultdict(float))
    for pod in kube.core.list_pod_for_all_namespaces().items:
        pool = node_pool.get(pod.spec.node_name or "")
        if not pool or pod.metadata.namespace == workload_namespace or pod.status.phase in ("Succeeded", "Failed"):
            continue
        for c in pod.spec.containers or []:
            for r, v in ((c.resources and c.resources.requests) or {}).items():
                out[pool][r] += float(parse_quantity(v))
    return {k: dict(v) for k, v in out.items()}


WATCH_SOURCE = "client watch: first observation of Workload condition Admitted=True (ms resolution)"
LIST_SOURCE = "client relist after a watch gap: first time seen Admitted (upper bound, not ms resolution)"
SERVER_SOURCE = "Workload Admitted lastTransitionTime (server clock, 1 s resolution; watch missed it)"


def _job_times(admitted: float, source: str, server_ts: float | None) -> JobTimes:
    server = datetime.fromtimestamp(server_ts, UTC).isoformat() if server_ts is not None else None
    return JobTimes(admitted=admitted, admission_source=source, admitted_server=server)  # server ts: cross-check only


def _parse_ts(v: str | None) -> float | None:
    if not v:
        return None
    return datetime.fromisoformat(v.replace("Z", "+00:00")).timestamp()


def _api_present(kube: Kube) -> bool:
    try:
        return kube.crd_exists(f"clusterqueues.{GROUP}")
    except ApiException:
        return False


def _cond_true(obj: dict[str, Any], typ: str) -> bool:
    return any(c.get("type") == typ and c.get("status") == "True" for c in obj.get("status", {}).get("conditions", []))


def _cq_active(kube: Kube, name: str) -> bool:
    return _cond_true(kube.custom.get_cluster_custom_object(GROUP, VERSION, "clusterqueues", name), "Active")


def _lq_active(kube: Kube, ns: str, name: str) -> bool:
    return _cond_true(kube.custom.get_namespaced_custom_object(GROUP, VERSION, ns, "localqueues", name), "Active")


register(KueueStack)
