"""Kubernetes access bound to one isolated kubeconfig.

Typed reads/writes use the official ``kubernetes`` Python client. Applying arbitrary upstream
manifests and Helm charts uses ``kubectl``/``helm`` with an explicit ``--kubeconfig`` (never the
user's default), because they already implement server-side apply, CRD ordering, etc.
"""

from __future__ import annotations

import json
import time
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Any

import urllib3
import yaml
from kubernetes import client, config
from kubernetes.client.rest import ApiException

from . import tools
from .errors import ComponentError, ExperimentTimeout
from .safety import OWNED_LABELS, assert_isolated_kubeconfig, assert_owned

ENV_MARKER = "kuberep-env"


def _describe(exc: Exception) -> str:
    if isinstance(exc, ApiException):
        return f"{exc.status} {exc.reason}"
    return f"{type(exc).__name__}: {str(exc)[:200]}"


class Kube:
    def __init__(self, kubeconfig: str | Path, *, context: str | None = None) -> None:
        self.kubeconfig = str(kubeconfig)
        assert_isolated_kubeconfig(self.kubeconfig)
        self.context = context
        self.api_client = config.new_client_from_config(config_file=self.kubeconfig, context=context)
        self.core = client.CoreV1Api(self.api_client)
        self.apps = client.AppsV1Api(self.api_client)
        self.batch = client.BatchV1Api(self.api_client)
        self.custom = client.CustomObjectsApi(self.api_client)
        self.ext = client.ApiextensionsV1Api(self.api_client)
        self.events = client.EventsV1Api(self.api_client)
        self.admreg = client.AdmissionregistrationV1Api(self.api_client)
        self.version = client.VersionApi(self.api_client)
        self.scheduling = client.SchedulingV1Api(self.api_client)

    # ------------------------------------------------------------- CLI helpers

    def kubectl(self, *args: str, input: str | None = None, check: bool = True, timeout: float = 600):
        cmd = ["kubectl", "--kubeconfig", self.kubeconfig]
        if self.context:
            cmd += ["--context", self.context]
        return tools.run([*cmd, *args], input=input, check=check, timeout=timeout)

    def helm(self, *args: str, timeout: float = 900):
        cmd = ["helm", "--kubeconfig", self.kubeconfig]
        if self.context:
            cmd += ["--kube-context", self.context]
        return tools.run([*cmd, *args], timeout=timeout)

    def apply_objects(self, objs: Iterable[dict[str, Any]], *, server_side: bool = False) -> None:
        docs = list(objs)
        if not docs:
            return
        text = yaml.safe_dump_all(docs, sort_keys=False)
        args = ["apply", "-f", "-"]
        if server_side:
            args += ["--server-side", "--force-conflicts"]
        self.kubectl(*args, input=text)

    def apply_file(self, path_or_url: str, *, server_side: bool = False) -> None:
        args = ["apply", "-f", path_or_url]
        if server_side:
            args += ["--server-side", "--force-conflicts"]
        self.kubectl(*args)

    # ------------------------------------------------------------- reads

    def server_version(self) -> str:
        return self.version.get_code().git_version

    def ensure_namespace(self, name: str, labels: dict[str, str] | None = None) -> None:
        body = client.V1Namespace(
            metadata=client.V1ObjectMeta(name=name, labels={**OWNED_LABELS, **(labels or {})})
        )
        try:
            self.core.create_namespace(body)
        except ApiException as exc:
            if exc.status != 409:
                raise
            # Never silently adopt a namespace someone else created.
            assert_owned(self.core.read_namespace(name).metadata.labels, f"namespace {name}")

    # ------------------------------------------------------------- environment identity

    def write_env_marker(self, env: str, uid: str) -> None:
        """Record which KubeREP environment owns this cluster (ConfigMap kube-system/kuberep-env)."""
        body = client.V1ConfigMap(
            metadata=client.V1ObjectMeta(name=ENV_MARKER, namespace="kube-system", labels=dict(OWNED_LABELS)),
            data={"env": env, "uid": uid},
        )
        try:
            self.core.create_namespaced_config_map("kube-system", body)
        except ApiException as exc:
            if exc.status != 409:
                raise
            self.core.replace_namespaced_config_map(ENV_MARKER, "kube-system", body)

    def read_env_marker(self) -> dict[str, str] | None:
        try:
            cm = self.core.read_namespaced_config_map(ENV_MARKER, "kube-system")
        except ApiException as exc:
            if exc.status == 404:
                return None
            raise
        return dict(cm.data or {})

    def namespace_exists(self, name: str) -> bool:
        try:
            self.core.read_namespace(name)
            return True
        except ApiException as exc:
            if exc.status == 404:
                return False
            raise

    def crd_exists(self, name: str) -> bool:
        try:
            self.ext.read_custom_resource_definition(name)
            return True
        except ApiException as exc:
            if exc.status == 404:
                return False
            raise

    def nodes(self) -> list[Any]:
        return self.core.list_node().items

    # ------------------------------------------------------------- waits

    def wait_for(
        self,
        what: str,
        predicate: Callable[[], bool],
        timeout: float,
        interval: float = 2.0,
        error: type[Exception] = ComponentError,
    ) -> float:
        """Poll ``predicate`` until true. Returns seconds waited."""
        start = time.monotonic()
        last_exc: Exception | None = None
        while True:
            try:
                if predicate():
                    return time.monotonic() - start
                last_exc = None
            except (ApiException, urllib3.exceptions.HTTPError, OSError) as exc:
                # transient during startup/restart: 5xx, connection refused, TLS EOF while the
                # apiserver behind a freshly started container is not serving yet
                last_exc = exc
            if time.monotonic() - start > timeout:
                detail = f" (last error: {_describe(last_exc)})" if last_exc else ""
                if error is ExperimentTimeout:
                    raise ExperimentTimeout(f"timed out after {timeout:.0f}s waiting for {what}{detail}")
                raise error(f"timed out after {timeout:.0f}s waiting for {what}{detail}")
            time.sleep(interval)

    def deployment_ready(self, namespace: str, name: str) -> bool:
        try:
            d = self.apps.read_namespaced_deployment(name, namespace)
        except ApiException as exc:
            if exc.status == 404:
                return False
            raise
        want = d.spec.replicas if d.spec.replicas is not None else 1
        st = d.status
        return (
            (st.observed_generation or 0) >= (d.metadata.generation or 0)
            and (st.updated_replicas or 0) >= want
            and (st.available_replicas or 0) >= want
        )

    def service_has_endpoints(self, namespace: str, name: str) -> bool:
        try:
            ep = self.core.read_namespaced_endpoints(name, namespace)
        except ApiException as exc:
            if exc.status == 404:
                return False
            raise
        return any(s.addresses for s in (ep.subsets or []))

    def nodes_ready(self, expected: int | None = None, selector: str | None = None) -> bool:
        items = self.core.list_node(label_selector=selector).items if selector else self.nodes()
        ready = [
            n for n in items if any(c.type == "Ready" and c.status == "True" for c in n.status.conditions or [])
        ]
        if expected is not None:
            return len(ready) >= expected
        return bool(items) and len(ready) == len(items)

    # ------------------------------------------------------------- diagnostics

    def dump_diagnostics(self, out: Path, namespaces: list[str] | None = None) -> list[str]:
        """Collect nodes, pods, events and recent pod logs. Best effort; returns files written."""
        out.mkdir(parents=True, exist_ok=True)
        written: list[str] = []

        def _w(name: str, data: Any) -> None:
            p = out / name
            text = data if isinstance(data, str) else json.dumps(data, indent=2, default=str)
            p.write_text(tools.redact(text))  # diagnostics are shared in bug reports (J-SEC-12)
            written.append(name)

        for args, name in [
            (["get", "nodes", "-o", "wide"], "nodes.txt"),
            (["get", "pods", "-A", "-o", "wide"], "pods.txt"),
            (["get", "events", "-A", "--sort-by=.lastTimestamp"], "events.txt"),
            (["version", "-o", "json"], "version.json"),
        ]:
            proc = self.kubectl(*args, check=False, timeout=60)
            _w(name, proc.stdout + proc.stderr)
        for ns in namespaces or []:
            if not self.namespace_exists(ns):
                continue
            pods = self.core.list_namespaced_pod(ns).items
            for pod in pods[:20]:
                for c in pod.spec.containers:
                    try:
                        log = self.core.read_namespaced_pod_log(
                            pod.metadata.name, ns, container=c.name, tail_lines=300
                        )
                    except ApiException:
                        continue
                    _w(f"logs-{ns}-{pod.metadata.name}-{c.name}.log", log)
        return written
