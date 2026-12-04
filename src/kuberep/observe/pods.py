"""Client-side pod lifecycle observer.

Kubernetes object timestamps (creationTimestamp, condition lastTransitionTime) have 1-second
resolution, which is too coarse for scheduling latency. The observer therefore watches pods and
records the *local monotonic-anchored wall clock* at which each transition is first seen. These
are measurements of what the API server reported, including watch delivery delay (typically a few
ms locally). Server-side timestamps are captured as well for cross-checking.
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

log = logging.getLogger("kuberep.observe")


def now() -> float:
    return time.time()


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
        self.errors: list[str] = []

    # --------------------------------------------------------------- recording
    def _update(self, pod: Any, ts: float, deleted: bool = False) -> None:
        name = pod.metadata.name
        with self.lock:
            rec = self.pods.get(name)
            if rec is None:
                labels = pod.metadata.labels or {}
                rec = PodRecord(name=name, job=labels.get("kuberep.dev/job"), labels=labels,
                                requests=_requests(pod), seen_created=ts)
                ct = pod.metadata.creation_timestamp
                rec.server_created = ct.isoformat() if ct else None
                self.pods[name] = rec
            if pod.spec.node_name and rec.seen_bound is None:
                rec.seen_bound = ts
                rec.node = pod.spec.node_name
            phase = pod.status.phase if pod.status else None
            rec.phase = phase
            if phase == "Running" and rec.seen_running is None:
                rec.seen_running = ts
            if phase in ("Succeeded", "Failed") and rec.seen_finished is None:
                rec.seen_finished = ts
            for c in (pod.status.conditions or []) if pod.status else []:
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
                        self._update(p, ts)
                    rv = lst.metadata.resource_version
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
                time.sleep(1)
            except Exception as exc:  # noqa: BLE001 - keep observing; record the problem
                self.errors.append(f"watch error: {exc!r}")
                time.sleep(1)
                rv = None

    def start(self) -> PodObserver:
        self._thread = threading.Thread(target=self._run, name="kuberep-pod-observer", daemon=True)
        self._thread.start()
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
                self._update(p, ts)
        except ApiException as exc:
            self.errors.append(f"final list failed: {exc.status}")

    def snapshot(self) -> list[PodRecord]:
        with self.lock:
            return [PodRecord(**asdict(r)) for r in self.pods.values()]
