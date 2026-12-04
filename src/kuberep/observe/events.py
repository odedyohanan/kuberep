"""Kubernetes event collection (events.k8s.io/v1; eventTime has microsecond precision).

Events are read as raw JSON: the typed client model rejects legacy events that have no
``eventTime`` (observed with kubernetes-client 37.x), which would otherwise abort collection.
"""

from __future__ import annotations

import json
from typing import Any

from ..kube import Kube


def collect_events(kube: Kube, namespace: str) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    cont: str | None = None
    while True:
        try:
            kw: dict[str, Any] = {"limit": 500, "_preload_content": False}
            if cont:
                kw["_continue"] = cont
            resp = kube.events.list_namespaced_event(namespace, **kw)
            data = json.loads(resp.data)
        except Exception as exc:  # noqa: BLE001 - events are best-effort observations
            return out + [{"error": f"event list failed: {type(exc).__name__}: {exc}"}]
        for e in data.get("items", []):
            reg = e.get("regarding") or {}
            meta = e.get("metadata") or {}
            out.append(
                {
                    "time": e.get("eventTime") or e.get("deprecatedLastTimestamp") or meta.get("creationTimestamp"),
                    "event_time_precise": e.get("eventTime"),
                    "type": e.get("type"),
                    "reason": e.get("reason"),
                    "action": e.get("action"),
                    "note": e.get("note"),
                    "reporting_controller": e.get("reportingController"),
                    "regarding": {"kind": reg.get("kind"), "name": reg.get("name")},
                    "count": e.get("deprecatedCount"),
                }
            )
        cont = (data.get("metadata") or {}).get("continue")
        if not cont:
            break
    out.sort(key=lambda x: x.get("time") or "")
    return out
