"""Functional checks for scheduling-stack components (registered on import).

Each check pushes a tiny job through the real stack and observes the outcome via the API:
  volcano-gang-job  2-pod Volcano Job (minAvailable=2) -> both pods bound by volcano-scheduler
  kueue-admit-job   suspended batch/v1 Job in a throw-away LocalQueue -> Workload Admitted, pod bound
Pods target a virtual (KWOK) node when the cluster has one, otherwise a real node (pause image).
Everything is created in the namespace ``kuberep-check`` with KubeREP ownership labels and is deleted
afterwards, also on failure.
"""

from __future__ import annotations

import time
from typing import Any

from kubernetes.client.rest import ApiException

from ..components import functional_check
from ..config import Component
from ..errors import CommandError, ComponentError
from ..kube import Kube
from ..safety import OWNED_LABELS
from ..topology import KWOK_TOLERATION, NODE_KIND_LABEL
from .base import PAUSE_IMAGE

CHECK_NAMESPACE = "kuberep-check"
CHECK_LABEL = "kuberep.dev/check"
CHECK_TIMEOUT = 150.0


def _pod_spec(kube: Kube, scheduler: str) -> dict[str, Any]:
    has_virtual = bool(kube.core.list_node(label_selector=f"{NODE_KIND_LABEL}=virtual", limit=1).items)
    spec: dict[str, Any] = {
        "schedulerName": scheduler,
        "restartPolicy": "Never",
        "terminationGracePeriodSeconds": 0,
        "containers": [{"name": "c", "image": PAUSE_IMAGE,
                        "resources": {"requests": {"cpu": "10m", "memory": "16Mi"}}}],
    }
    if has_virtual:
        spec["tolerations"] = [KWOK_TOLERATION]
        spec["nodeSelector"] = {NODE_KIND_LABEL: "virtual"}
    return spec


def _bound_pods(kube: Kube, selector: str) -> list[Any]:
    pods = kube.core.list_namespaced_pod(CHECK_NAMESPACE, label_selector=selector).items
    return [p for p in pods if p.spec.node_name]


def _wait(what: str, pred, timeout: float = CHECK_TIMEOUT) -> float:  # noqa: ANN001
    t0 = time.monotonic()
    last: Exception | None = None
    while time.monotonic() - t0 < timeout:
        try:
            if pred():
                return time.monotonic() - t0
        except ApiException as exc:
            last = exc
        time.sleep(1.0)
    raise ComponentError(f"functional check timed out after {timeout:.0f}s waiting for {what}"
                         + (f" (last error {last.status})" if last else ""))


def _apply(kube: Kube, objs: list[dict[str, Any]], server_side: bool = False) -> None:
    """Apply through the component's webhooks. A webhook whose Service already has endpoints may still
    refuse connections for a few seconds; surface that as ComponentError so ``verify()`` retries."""
    try:
        kube.apply_objects(objs, server_side=server_side)
    except CommandError as exc:
        raise ComponentError(f"submitting functional-check objects failed: {str(exc)[-300:]}") from exc


def _cleanup_namespace(kube: Kube) -> None:
    kube.kubectl("delete", "namespace", CHECK_NAMESPACE, "--ignore-not-found", "--wait=true", "--timeout=120s",
                 check=False, timeout=180)


# ---------------------------------------------------------------------------------------- volcano


def queue_open(kube: Kube, name: str) -> bool:
    try:
        q = kube.custom.get_cluster_custom_object("scheduling.volcano.sh", "v1beta1", "queues", name)
    except ApiException as exc:
        if exc.status == 404:
            return False
        raise
    return q.get("status", {}).get("state") == "Open"


@functional_check("volcano-gang-job")
def volcano_gang_job(kube: Kube, comp: Component) -> str:
    kube.ensure_namespace(CHECK_NAMESPACE)
    labels = {**OWNED_LABELS, CHECK_LABEL: "volcano"}
    job = {
        "apiVersion": "batch.volcano.sh/v1alpha1",
        "kind": "Job",
        "metadata": {"name": "kuberep-volcano-check", "namespace": CHECK_NAMESPACE, "labels": labels},
        "spec": {
            "schedulerName": "volcano",
            "queue": "default",
            "minAvailable": 2,
            "tasks": [{"name": "t", "replicas": 2,
                       "template": {"metadata": {"labels": labels}, "spec": _pod_spec(kube, "volcano")}}],
        },
    }
    t0 = time.monotonic()
    try:
        # the scheduler creates/opens the 'default' queue in its first cycles (upstream issue #6306)
        _wait("Volcano 'default' queue Open", lambda: queue_open(kube, "default"))
        _apply(kube, [job])  # goes through Volcano's mutating + validating webhooks
        sel = f"{CHECK_LABEL}=volcano"
        _wait("2 Volcano pods bound", lambda: len(_bound_pods(kube, sel)) >= 2)
        pods = _bound_pods(kube, sel)
        if any(p.spec.scheduler_name != "volcano" for p in pods):
            raise ComponentError("volcano check pods were not handled by volcano-scheduler")
        pg = kube.custom.list_namespaced_custom_object("scheduling.volcano.sh", "v1beta1", CHECK_NAMESPACE,
                                                       "podgroups")["items"]
        min_member = pg[0]["spec"].get("minMember") if pg else None
        return (f"2-pod gang job (PodGroup minMember={min_member}) bound by volcano-scheduler in "
                f"{time.monotonic() - t0:.1f}s on {sorted({p.spec.node_name for p in pods})}")
    finally:
        kube.kubectl("delete", "jobs.batch.volcano.sh", "-n", CHECK_NAMESPACE, "--all", "--ignore-not-found",
                     "--wait=true", "--timeout=60s", check=False, timeout=120)
        _cleanup_namespace(kube)


# ---------------------------------------------------------------------------------------- kueue

KQ = ("kueue.x-k8s.io", "v1beta2")


def _kueue_objects() -> list[dict[str, Any]]:
    labels = {**OWNED_LABELS, CHECK_LABEL: "kueue"}
    gv = "/".join(KQ)
    return [
        {"apiVersion": gv, "kind": "ResourceFlavor", "metadata": {"name": "kuberep-check", "labels": labels}},
        {"apiVersion": gv, "kind": "ClusterQueue", "metadata": {"name": "kuberep-check", "labels": labels},
         "spec": {"namespaceSelector": {"matchLabels": {"kubernetes.io/metadata.name": CHECK_NAMESPACE}},
                  "resourceGroups": [{"coveredResources": ["cpu", "memory"], "flavors": [
                      {"name": "kuberep-check", "resources": [{"name": "cpu", "nominalQuota": "1"},
                                                              {"name": "memory", "nominalQuota": "1Gi"}]}]}]}},
        {"apiVersion": gv, "kind": "LocalQueue",
         "metadata": {"name": "kuberep-check", "namespace": CHECK_NAMESPACE, "labels": labels},
         "spec": {"clusterQueue": "kuberep-check"}},
    ]


@functional_check("kueue-admit-job")
def kueue_admit_job(kube: Kube, comp: Component) -> str:
    kube.ensure_namespace(CHECK_NAMESPACE)
    labels = {**OWNED_LABELS, CHECK_LABEL: "kueue"}
    t0 = time.monotonic()
    try:
        # server-side apply goes through Kueue's validating/mutating webhooks
        _apply(kube, _kueue_objects(), server_side=True)
        job = {
            "apiVersion": "batch/v1", "kind": "Job",
            "metadata": {"name": "kuberep-kueue-check", "namespace": CHECK_NAMESPACE,
                         "labels": {**labels, "kueue.x-k8s.io/queue-name": "kuberep-check"}},
            "spec": {"suspend": True, "backoffLimit": 0,
                     "template": {"metadata": {"labels": labels}, "spec": _pod_spec(kube, "default-scheduler")}},
        }
        _apply(kube, [job])

        def admitted() -> bool:
            items = kube.custom.list_namespaced_custom_object(*KQ, CHECK_NAMESPACE, "workloads")["items"]
            return any(c.get("type") == "Admitted" and c.get("status") == "True"
                       for w in items for c in w.get("status", {}).get("conditions", []))

        _wait("Kueue Workload Admitted", admitted)
        t_adm = time.monotonic() - t0
        _wait("admitted Job's pod bound", lambda: bool(_bound_pods(kube, f"{CHECK_LABEL}=kueue")))
        node = _bound_pods(kube, f"{CHECK_LABEL}=kueue")[0].spec.node_name
        return f"Workload admitted after {t_adm:.1f}s, pod bound to {node} after {time.monotonic() - t0:.1f}s"
    finally:
        # order matters: Job -> Workload -> LocalQueue -> ClusterQueue -> ResourceFlavor (finalizers)
        kube.kubectl("delete", "jobs.batch", "-n", CHECK_NAMESPACE, "--all", "--ignore-not-found",
                     "--cascade=foreground", "--wait=true", "--timeout=60s", check=False, timeout=120)
        for kind, ns in (("workloads", True), ("localqueues", True), ("clusterqueues", False),
                         ("resourceflavors", False)):
            args = ["-n", CHECK_NAMESPACE, "--all"] if ns else ["kuberep-check"]
            kube.kubectl("delete", f"{kind}.kueue.x-k8s.io", *args, "--ignore-not-found", "--wait=true",
                         "--timeout=60s", check=False, timeout=120)
        _cleanup_namespace(kube)


# ---------------------------------------------------------------------------------------- generic


def pods_admissible(kube: Kube, namespace: str) -> None:
    """Server-side dry-run create of a pod: runs every admission webhook that matches a pod.

    Used after stack switches to prove no fail-closed webhook of a removed component is left behind.
    """
    body = {"apiVersion": "v1", "kind": "Pod",
            "metadata": {"generateName": "kuberep-probe-", "namespace": namespace, "labels": dict(OWNED_LABELS)},
            "spec": {"containers": [{"name": "c", "image": PAUSE_IMAGE}]}}
    try:
        kube.core.create_namespaced_pod(namespace, body, dry_run="All")
    except ApiException as exc:
        raise ComponentError(f"pod creation in '{namespace}' is rejected: {exc.status} {exc.reason}: "
                             f"{(exc.body or '')[:300]}",
                             hint="a webhook of a removed component may still be registered; "
                                  "check `kubectl get mutatingwebhookconfigurations`") from exc


# ---------------------------------------------------------------------------------------- removal


def verify_removed(kube: Kube, comp: Component, scheduler_name: str | None = None) -> list[str]:
    """Return leftovers of an uninstalled component (empty list == really gone).

    Checks webhook configurations, CRDs (explicit + by group), namespaces, readiness deployments and,
    if given, pods still carrying the removed stack's ``schedulerName``.
    """
    spec, u = comp.spec, comp.spec.uninstall
    left: list[str] = []
    for wh in u.webhook_configurations:
        kind, _, name = wh.partition(":")
        try:
            if kind == "validating":
                kube.admreg.read_validating_webhook_configuration(name)
            else:
                kube.admreg.read_mutating_webhook_configuration(name)
            left.append(f"{kind}webhookconfiguration/{name}")
        except ApiException as exc:
            if exc.status != 404:
                left.append(f"{kind}webhookconfiguration/{name} (unreadable: {exc.status})")
    crds = [c.metadata.name for c in kube.ext.list_custom_resource_definition().items]
    for c in crds:
        if c in u.crds or c in spec.readiness.crds or any(c.endswith("." + g) for g in u.crd_groups):
            left.append(f"crd/{c}")
    for ns in u.namespaces:
        if kube.namespace_exists(ns):
            left.append(f"namespace/{ns}")
    ns = spec.namespace or "default"
    for d in spec.readiness.deployments:
        try:
            kube.apps.read_namespaced_deployment(d, ns)
            left.append(f"deployment/{ns}/{d}")
        except ApiException as exc:
            if exc.status != 404:
                left.append(f"deployment/{ns}/{d} (unreadable: {exc.status})")
    for item in u.cluster_scoped:
        kind, _, name = item.partition("/")
        proc = kube.kubectl("get", kind, name, "--ignore-not-found", "-o", "name", check=False, timeout=60)
        if proc.stdout.strip():
            left.append(item)
    if scheduler_name:
        pods = kube.core.list_pod_for_all_namespaces().items
        left += [f"pod/{p.metadata.namespace}/{p.metadata.name} (schedulerName={scheduler_name})"
                 for p in pods if p.spec.scheduler_name == scheduler_name]
    return left


# ---------------------------------------------------------------------------------------- kai


@functional_check("kai-gpu-job")
def kai_gpu_job(kube: Kube, comp: Component) -> str:
    kube.ensure_namespace(CHECK_NAMESPACE)
    labels = {**OWNED_LABELS, CHECK_LABEL: "kai", "kai.scheduler/queue": "default-queue"}
    spec = _pod_spec(kube, "kai-scheduler")
    gpu_nodes = [n for n in kube.nodes() if float((n.status.allocatable or {}).get("nvidia.com/gpu", "0") or 0) > 0]
    if gpu_nodes:
        spec["containers"][0]["resources"] = {"requests": {"cpu": "10m", "memory": "16Mi", "nvidia.com/gpu": "1"},
                                              "limits": {"nvidia.com/gpu": "1"}}
    job = {"apiVersion": "batch/v1", "kind": "Job",
           "metadata": {"name": "kuberep-kai-check", "namespace": CHECK_NAMESPACE, "labels": labels},
           "spec": {"parallelism": 2, "completions": 2, "backoffLimit": 0,
                    "template": {"metadata": {"labels": labels}, "spec": spec}}}
    t0 = time.monotonic()
    try:
        # the queue controller creates default-queue shortly after the operator starts
        _wait("KAI default-queue", lambda: bool(kube.custom.get_cluster_custom_object(
            "scheduling.run.ai", "v2", "queues", "default-queue")))
        _apply(kube, [job])
        sel = f"{CHECK_LABEL}=kai"
        _wait("2 KAI pods bound", lambda: len(_bound_pods(kube, sel)) >= 2)
        pods = _bound_pods(kube, sel)
        if any(p.spec.scheduler_name != "kai-scheduler" for p in pods):
            raise ComponentError("KAI check pods were not handled by kai-scheduler")
        return (f"2-pod Job ({'1 GPU/pod' if gpu_nodes else 'no GPU'}) bound by kai-scheduler in "
                f"{time.monotonic() - t0:.1f}s on {sorted({p.spec.node_name for p in pods})}")
    finally:
        kube.kubectl("delete", "jobs.batch", "-n", CHECK_NAMESPACE, "--all", "--ignore-not-found",
                     "--wait=true", "--timeout=60s", check=False, timeout=120)
        _cleanup_namespace(kube)
