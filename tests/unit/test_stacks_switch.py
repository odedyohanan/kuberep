"""Post-uninstall contamination check (no cluster)."""

from __future__ import annotations

from types import SimpleNamespace

from kubernetes.client.rest import ApiException

from kuberep.catalog import Catalog
from kuberep.scheduling.checks import verify_removed


def _404(*_a, **_k):
    raise ApiException(status=404)


class FakeKube:
    def __init__(self, webhooks=(), crds=(), namespaces=(), deployments=(), pods=()):
        def read_wh(name):
            if name not in webhooks:
                _404()

        def read_dep(name, ns):
            if name not in deployments:
                _404()

        self.admreg = SimpleNamespace(read_validating_webhook_configuration=read_wh,
                                      read_mutating_webhook_configuration=read_wh)
        self.ext = SimpleNamespace(list_custom_resource_definition=lambda: SimpleNamespace(
            items=[SimpleNamespace(metadata=SimpleNamespace(name=c)) for c in crds]))
        self.apps = SimpleNamespace(read_namespaced_deployment=read_dep)
        self.core = SimpleNamespace(list_pod_for_all_namespaces=lambda: SimpleNamespace(items=[
            SimpleNamespace(metadata=SimpleNamespace(namespace="ns", name=n), spec=SimpleNamespace(scheduler_name=s))
            for n, s in pods]))
        self._ns = set(namespaces)

    def namespace_exists(self, n):
        return n in self._ns

    def kubectl(self, *a, **k):
        return SimpleNamespace(stdout="")


def test_clean_cluster_has_no_leftovers():
    comp = Catalog.load().component("kueue")
    assert verify_removed(FakeKube(crds=["stages.kwok.x-k8s.io"], namespaces=["kube-system"]), comp) == []


def test_leftovers_are_reported():
    comp = Catalog.load().component("volcano")
    kube = FakeKube(webhooks={"volcano-admission-service-jobs-mutate"}, crds=["queues.scheduling.volcano.sh"],
                    namespaces=["volcano-system"], deployments={"volcano-scheduler"},
                    pods=[("p1", "volcano"), ("p2", "default-scheduler")])
    left = verify_removed(kube, comp, scheduler_name="volcano")
    assert "mutatingwebhookconfiguration/volcano-admission-service-jobs-mutate" in left
    assert "crd/queues.scheduling.volcano.sh" in left
    assert "namespace/volcano-system" in left
    assert "deployment/volcano-system/volcano-scheduler" in left
    assert any(x.startswith("pod/ns/p1") for x in left) and not any("p2" in x for x in left)
