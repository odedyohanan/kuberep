#!/usr/bin/env python3
"""greeting-operator: a deliberately tiny Kubernetes controller (Python standard library only).

Reconciles ``Greeting`` objects (demo.kuberep.dev/v1alpha1) into an owned ConfigMap:

    Greeting hello {spec: {name: World, greeting: Hello}}
      -> ConfigMap greeting-hello {data: {message: "Hello, World!", observedGeneration: "1"}}
      -> Greeting status {ready: true, observedGeneration: 1, configMap: greeting-hello}

Behaviour exercised by KubeREP's ``reconciliation`` scenarios:
  * watches Greetings and the ConfigMaps it manages (deleted/drifted ConfigMaps are restored),
  * owner references make Kubernetes garbage-collect the ConfigMap when the Greeting is deleted,
  * an invalid ``spec.name`` is reported in ``status.error`` (ready=false) instead of crashing,
  * on (re)start it lists everything and reconciles it again (restart recovery),
  * every reconcile logs one line: ``reconcile NS/NAME generation=G result=ok|error duration_ms=D``.

Why no client library: the image is built without any network access during ``docker build``
(no pip install), which keeps it small and works behind TLS-intercepting proxies. The official
``kubernetes`` client or kopf are better choices for real operators.
"""

from __future__ import annotations

import http.client
import json
import logging
import os
import re
import signal
import ssl
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import quote

SA_DIR = "/var/run/secrets/kubernetes.io/serviceaccount"
GROUP, VERSION, PLURAL, KIND = "demo.kuberep.dev", "v1alpha1", "greetings", "Greeting"
MANAGED_BY = "greeting-operator"
OWNER_LABEL = "demo.kuberep.dev/greeting"
NAME_RE = re.compile(r"^[A-Za-z][A-Za-z .'-]{0,62}$")
PROPAGATED_LABEL_PREFIX = "kuberep.dev/"  # copied from the Greeting to the ConfigMap

log = logging.getLogger("greeting-operator")


class ApiError(Exception):
    def __init__(self, status: int, body: object) -> None:
        super().__init__(f"HTTP {status}: {body}")
        self.status = status


class Api:
    """Minimal in-cluster Kubernetes REST client (service-account token + CA)."""

    def __init__(self) -> None:
        self.host = os.environ["KUBERNETES_SERVICE_HOST"]
        self.port = int(os.environ.get("KUBERNETES_SERVICE_PORT", "443"))
        self.ssl = ssl.create_default_context(cafile=f"{SA_DIR}/ca.crt")

    def _conn(self, timeout: float) -> http.client.HTTPSConnection:
        return http.client.HTTPSConnection(self.host, self.port, context=self.ssl, timeout=timeout)

    def _headers(self, content_type: str | None = None) -> dict[str, str]:
        with open(f"{SA_DIR}/token") as fh:  # re-read: projected tokens rotate
            token = fh.read().strip()
        h = {"Authorization": f"Bearer {token}", "Accept": "application/json"}
        if content_type:
            h["Content-Type"] = content_type
        return h

    def call(self, method: str, path: str, body: object = None,
             content_type: str = "application/json") -> tuple[int, dict]:
        conn = self._conn(30)
        try:
            data = json.dumps(body).encode() if body is not None else None
            conn.request(method, path, body=data, headers=self._headers(content_type if data else None))
            resp = conn.getresponse()
            raw = resp.read()
        finally:
            conn.close()
        obj = json.loads(raw) if raw else {}
        if resp.status >= 400 and resp.status != 404:
            raise ApiError(resp.status, obj.get("message", obj))
        return resp.status, obj

    def watch(self, path: str, timeout_s: int = 240):
        """Yield watch events (dicts with type/object) until the server closes the stream."""
        conn = self._conn(timeout_s + 30)
        try:
            conn.request("GET", path, headers=self._headers())
            resp = conn.getresponse()
            if resp.status != 200:
                raise ApiError(resp.status, resp.read()[:300])
            while True:
                line = resp.readline()
                if not line:
                    return
                if line.strip():
                    yield json.loads(line)
        finally:
            conn.close()


class WorkQueue:
    """De-duplicating work queue keyed by (namespace, name)."""

    def __init__(self) -> None:
        self._items: list[tuple[str, str]] = []
        self._cv = threading.Condition()

    def add(self, key: tuple[str, str]) -> None:
        with self._cv:
            if key not in self._items:
                self._items.append(key)
                self._cv.notify()

    def get(self) -> tuple[str, str]:
        with self._cv:
            while not self._items:
                self._cv.wait()
            return self._items.pop(0)


class Controller:
    def __init__(self, api: Api) -> None:
        self.api = api
        self.queue = WorkQueue()
        self.synced = {"greetings": False, "configmaps": False}
        self.reconciles = 0

    # ------------------------------------------------------------------ paths
    @staticmethod
    def greeting_path(ns: str, name: str = "", sub: str = "") -> str:
        p = f"/apis/{GROUP}/{VERSION}/namespaces/{quote(ns)}/{PLURAL}"
        return p + (f"/{quote(name)}" if name else "") + (f"/{sub}" if sub else "")

    @staticmethod
    def cm_path(ns: str, name: str = "") -> str:
        return f"/api/v1/namespaces/{quote(ns)}/configmaps" + (f"/{quote(name)}" if name else "")

    # ------------------------------------------------------------------ reconcile
    def reconcile(self, ns: str, name: str) -> None:
        t0 = time.monotonic()
        status, g = self.api.call("GET", self.greeting_path(ns, name))
        if status == 404:
            log.info("reconcile %s/%s result=gone duration_ms=%.1f", ns, name, (time.monotonic() - t0) * 1000)
            return  # the owned ConfigMap is garbage-collected by Kubernetes via ownerReferences
        self.reconciles += 1
        meta, spec = g["metadata"], g.get("spec") or {}
        gen = int(meta.get("generation", 0))
        who, greeting = str(spec.get("name", "")), str(spec.get("greeting", "Hello"))
        if not NAME_RE.match(who):
            err = f"invalid spec.name {who!r}: must start with a letter and contain only letters, spaces, . ' -"
            self.patch_status(ns, name, g, {"ready": False, "observedGeneration": gen, "error": err})
            log.warning("reconcile %s/%s generation=%d result=error duration_ms=%.1f error=%s",
                        ns, name, gen, (time.monotonic() - t0) * 1000, err)
            return
        cm_name = f"greeting-{name}"
        labels = {"app.kubernetes.io/managed-by": MANAGED_BY, OWNER_LABEL: name}
        labels.update({k: v for k, v in (meta.get("labels") or {}).items() if k.startswith(PROPAGATED_LABEL_PREFIX)})
        desired = {"message": f"{greeting}, {who}!", "observedGeneration": str(gen)}
        status, cm = self.api.call("GET", self.cm_path(ns, cm_name))
        if status == 404:
            action = "created"
            self.api.call("POST", self.cm_path(ns), {
                "apiVersion": "v1", "kind": "ConfigMap",
                "metadata": {"name": cm_name, "namespace": ns, "labels": labels, "ownerReferences": [{
                    "apiVersion": f"{GROUP}/{VERSION}", "kind": KIND, "name": name, "uid": meta["uid"],
                    "controller": True, "blockOwnerDeletion": True}]},
                "data": desired,
            })
        elif cm.get("data") != desired or any((cm["metadata"].get("labels") or {}).get(k) != v
                                              for k, v in labels.items()):
            action = "updated"
            self.api.call("PATCH", self.cm_path(ns, cm_name),
                          {"metadata": {"labels": labels}, "data": desired}, "application/merge-patch+json")
        else:
            action = "unchanged"
        self.patch_status(ns, name, g, {"ready": True, "observedGeneration": gen, "configMap": cm_name,
                                        "message": desired["message"], "error": None})
        log.info("reconcile %s/%s generation=%d result=ok action=%s duration_ms=%.1f",
                 ns, name, gen, action, (time.monotonic() - t0) * 1000)

    def patch_status(self, ns: str, name: str, g: dict, status: dict) -> None:
        current = g.get("status") or {}
        if all(current.get(k) == v for k, v in status.items()):
            return  # avoid needless writes (and the watch events they would cause)
        self.api.call("PATCH", self.greeting_path(ns, name, "status"), {"status": status},
                      "application/merge-patch+json")

    # ------------------------------------------------------------------ informers
    def informer(self, kind: str, list_path: str, key_of) -> None:  # noqa: ANN001
        sep = "&" if "?" in list_path else "?"
        rv = None
        while True:
            try:
                if rv is None:
                    _, lst = self.api.call("GET", list_path)
                    rv = lst["metadata"]["resourceVersion"]
                    for item in lst.get("items", []):
                        key = key_of(item)
                        if key:
                            self.queue.add(key)
                    self.synced[kind] = True
                    log.info("informer %s synced (%d objects)", kind, len(lst.get("items", [])))
                path = f"{list_path}{sep}watch=1&allowWatchBookmarks=true&timeoutSeconds=240&resourceVersion={rv}"
                for ev in self.api.watch(path):
                    obj = ev.get("object") or {}
                    if ev.get("type") == "ERROR":
                        log.info("informer %s: watch error %s, relisting", kind, obj.get("message"))
                        rv = None
                        break
                    rv = obj.get("metadata", {}).get("resourceVersion", rv)
                    if ev.get("type") != "BOOKMARK":
                        key = key_of(obj)
                        if key:
                            self.queue.add(key)
            except Exception as exc:  # noqa: BLE001 - keep the informer alive, relist
                log.warning("informer %s: %s; relisting in 1s", kind, exc)
                rv = None
                time.sleep(1)

    def worker(self) -> None:
        while True:
            ns, name = self.queue.get()
            try:
                self.reconcile(ns, name)
            except Exception as exc:  # noqa: BLE001 - requeue with a small backoff
                log.warning("reconcile %s/%s result=exception error=%s; requeueing", ns, name, exc)
                time.sleep(1)
                self.queue.add((ns, name))

    def run(self) -> None:
        threading.Thread(target=self.informer, daemon=True, args=(
            "greetings", f"/apis/{GROUP}/{VERSION}/{PLURAL}",
            lambda o: (o["metadata"]["namespace"], o["metadata"]["name"]) if o.get("metadata") else None)).start()
        threading.Thread(target=self.informer, daemon=True, args=(
            "configmaps", f"/api/v1/configmaps?labelSelector=app.kubernetes.io%2Fmanaged-by%3D{MANAGED_BY}",
            lambda o: (o["metadata"]["namespace"], o["metadata"]["labels"][OWNER_LABEL])
            if (o.get("metadata", {}).get("labels") or {}).get(OWNER_LABEL) else None)).start()
        self.worker()


def serve_health(ctrl: Controller, port: int) -> None:
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            ok = self.path == "/healthz" or (self.path == "/readyz" and all(ctrl.synced.values()))
            self.send_response(200 if ok else 503)
            self.end_headers()
            self.wfile.write(b"ok\n" if ok else b"not synced\n")

        def log_message(self, *args: object) -> None:
            pass

    HTTPServer(("", port), Handler).serve_forever()


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    signal.signal(signal.SIGTERM, lambda *_: os._exit(0))
    ctrl = Controller(Api())
    threading.Thread(target=serve_health, args=(ctrl, int(os.environ.get("HEALTH_PORT", "8080"))),
                     daemon=True).start()
    log.info("greeting-operator starting (watching %s.%s in all namespaces)", PLURAL, GROUP)
    ctrl.run()


if __name__ == "__main__":
    main()
