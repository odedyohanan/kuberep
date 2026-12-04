"""Client-side pod lifecycle observer.

Kubernetes object timestamps (creationTimestamp, condition lastTransitionTime) have 1-second
resolution, which is too coarse for scheduling latency. The observer therefore watches pods and
records the client clock (``observe.clock.now``, monotonic-anchored) at which each transition is
first seen. These are measurements of what the API server reported, including watch delivery delay
(typically a few ms locally). Server-side timestamps are captured as well for cross-checking.

Records first seen through a LIST (initial list, or relist after a watch gap) are marked
``observed_via="list"``: their transition times are not precise and are excluded from latency
distributions (and counted). Deleted pods are kept with ``seen_deleted``; pods carrying a
``DisruptionTarget`` condition are counted as preempted/evicted.
"""

from __future__ import annotations

import logging
import threading
import time
from dataclasses import asdict, dataclass, field
from typing import Any

from kubernetes import watch
from kubernetes.client.rest import ApiException

from ..kube import Kube
from .clock import now

log = logging.getLogger("kuberep.observe")




@dataclass
class PodRecord:
    name: str
    job: str | None
    labels: dict[str, str] = field(default_factory=dict)
    requests: dict[str, str] = field(default_factory=dict)
    seen_created: float | None = None
    seen_bound: float | None = None
    seen_running: float | None = None
    seen_finished: float | None = None
    node: str | None = None
    phase: str | None = None
    server_created: str | None = None
    server_scheduled: str | None = None
    unschedulable_reason: str | None = None
    seen_deleted: float | None = None
    disruption_reason: str | None = None  # DisruptionTarget condition reason (e.g. PreemptionByScheduler)
    observed_via: str = "watch"  # watch | list
    bound_via: str | None = None  # how the binding was first observed: watch (event time) | list (relist: upper bound)

    @property
    def preempted(self) -> bool:
        return self.disruption_reason is not None

    @property
    def active(self) -> bool:
        """Bound and holding resources (not finished, not deleted)."""
        return bool(self.node) and self.seen_finished is None and self.seen_deleted is None

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


def _requests(pod: Any) -> dict[str, str]:
    out: dict[str, str] = {}
    for c in pod.spec.containers or []:
        for k, v in ((c.resources and c.resources.requests) or {}).items():
            out[k] = v  # single-container workloads; first wins is fine
    return out


class PodObserver:
    def __init__(self, kube: Kube, namespace: str, selector: str) -> None:
        self.kube = kube
        self.namespace = namespace
        self.selector = selector
        self.pods: dict[str, PodRecord] = {}
        self.lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._established = threading.Event()
        self.errors: list[str] = []
        self.relists = 0

    # --------------------------------------------------------------- recording
    def _update(self, pod: Any, ts: float, deleted: bool = False, via: str = "watch") -> None:
        name = pod.metadata.name
        with self.lock:
            rec = self.pods.get(name)
            if rec is None:
                labels = pod.metadata.labels or {}
                rec = PodRecord(name=name, job=labels.get("kuberep.dev/job"), labels=labels,
                                requests=_requests(pod), seen_created=ts, observed_via=via)
                ct = pod.metadata.creation_timestamp
                rec.server_created = ct.isoformat() if ct else None
                self.pods[name] = rec
            if pod.spec.node_name and rec.seen_bound is None:
                rec.seen_bound = ts
                rec.bound_via = via
                rec.node = pod.spec.node_name
            phase = pod.status.phase if pod.status else None
            rec.phase = phase
            if phase == "Running" and rec.seen_running is None:
                rec.seen_running = ts
            if phase in ("Succeeded", "Failed") and rec.seen_finished is None:
                rec.seen_finished = ts
            if deleted and rec.seen_deleted is None:
                rec.seen_deleted = ts
            for c in (pod.status.conditions or []) if pod.status else []:
                if c.type == "DisruptionTarget" and c.status == "True" and rec.disruption_reason is None:
                    rec.disruption_reason = c.reason or "DisruptionTarget"
                if c.type == "PodScheduled":
                    if c.status == "True" and c.last_transition_time:
                        rec.server_scheduled = c.last_transition_time.isoformat()
                    elif c.status == "False":
                        rec.unschedulable_reason = (c.message or c.reason or "")[:300]

    def _run(self) -> None:
        rv: str | None = None
        while not self._stop.is_set():
            try:
                if rv is None:
                    lst = self.kube.core.list_namespaced_pod(self.namespace, label_selector=self.selector)
                    ts = now()
                    for p in lst.items:
                        self._update(p, ts, via="list")
                    rv = lst.metadata.resource_version
                    if self._established.is_set():
                        self.relists += 1
                    self._established.set()
                w = watch.Watch()
                for ev in w.stream(
                    self.kube.core.list_namespaced_pod,
                    self.namespace,
                    label_selector=self.selector,
                    resource_version=rv,
                    timeout_seconds=5,
                    allow_watch_bookmarks=True,
                ):
                    ts = now()
                    obj = ev["object"]
                    if ev["type"] == "BOOKMARK":
                        rv = obj["metadata"]["resourceVersion"] if isinstance(obj, dict) else rv
                        continue
                    rv = obj.metadata.resource_version
                    self._update(obj, ts, deleted=ev["type"] == "DELETED")
                    if self._stop.is_set():
                        w.stop()
                        break
            except ApiException as exc:
                if exc.status == 410:
                    rv = None
                    continue
                self.errors.append(f"watch error {exc.status}: {exc.reason}")
                rv = None
                time.sleep(1)
            except Exception as exc:  # noqa: BLE001 - keep observing; record the problem
                self.errors.append(f"watch error: {exc!r}")
                time.sleep(1)
                rv = None

    def start(self, timeout: float = 30) -> PodObserver:
        """Start observing; returns once the initial LIST is done so no submission can race it."""
        self._thread = threading.Thread(target=self._run, name="kuberep-pod-observer", daemon=True)
        self._thread.start()
        if not self._established.wait(timeout):
            self.errors.append("observer did not establish its initial list within timeout")
        return self

    def stop(self) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=15)
        # final reconciliation pass so late transitions are not lost
        try:
            lst = self.kube.core.list_namespaced_pod(self.namespace, label_selector=self.selector)
            ts = now()
            for p in lst.items:
                self._update(p, ts, via="list")
            names = {p.metadata.name for p in lst.items}
            with self.lock:
                for rec in self.pods.values():  # vanished between last watch event and now
                    if rec.name not in names and rec.seen_deleted is None:
                        rec.seen_deleted = ts
        except ApiException as exc:
            self.errors.append(f"final list failed: {exc.status}")

    def snapshot(self) -> list[PodRecord]:
        with self.lock:
            return [PodRecord(**asdict(r)) for r in self.pods.values()]
