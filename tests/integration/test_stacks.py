"""Real-cluster tests for the Volcano and Kueue stacks (slow: creates a hybrid kind+KWOK cluster).

Run: pytest -m integration tests/integration/test_stacks.py
Needs docker, kind, kubectl, helm and network access to the pinned upstream charts/manifests.
Set KUBEREP_IT_ENV to change the environment name (default 'it-stacks').
"""

from __future__ import annotations

import os

import pytest

from kuberep.lab import Lab
from kuberep.safety import WORKLOAD_NAMESPACE

pytestmark = pytest.mark.integration

ENV = os.environ.get("KUBEREP_IT_ENV", "it-stacks")


@pytest.fixture(scope="module")
def lab(tmp_path_factory):
    lab = Lab("batch-scheduling", name=ENV, persistent=True, results_dir=tmp_path_factory.mktemp("results"))
    lab.up()
    try:
        yield lab
    finally:
        lab.down()


def _webhooks(lab: Lab) -> set[str]:
    m = {w.metadata.name for w in lab.kube.admreg.list_mutating_webhook_configuration().items}
    v = {w.metadata.name for w in lab.kube.admreg.list_validating_webhook_configuration().items}
    return m | v


def _assert_ok(result):
    assert result.ok, result.error
    assert result.metric("jobs_completed").value == result.metric("jobs_submitted").value


def test_volcano_then_kueue_then_default_in_place(lab: Lab):
    # default -> volcano
    lab.use_scheduling_stack("volcano")
    assert lab._switch_check["clean"] and lab._switch_check["pods_admissible"]
    r = lab.run("mixed-job-sizes", seed=7, smoke=True)
    _assert_ok(r)
    assert r.stack == "volcano"
    assert not lab.kube.custom.list_cluster_custom_object("scheduling.volcano.sh", "v1beta1", "queues",
                                                          label_selector="kuberep.dev/owned-by=kuberep")["items"]

    # volcano -> kueue: volcano must be fully gone
    lab.use_scheduling_stack("kueue")
    chk = lab._switch_check
    assert chk["removed"] == ["volcano"] and chk["leftovers"] == [] and chk["fallback"] is None
    assert not any(w.startswith("volcano-") for w in _webhooks(lab))
    v = lab.verify()  # readiness + Kueue's functional check (admits a throw-away Job)
    assert v["ok"], v
    assert any(c["name"] == "component:kueue" and "functional check" in c["detail"] for c in v["checks"])
    r = lab.run("mixed-job-sizes", seed=7, smoke=True)
    _assert_ok(r)
    assert r.metric("admission_wait_s").provenance == "measured"
    for kind in ("clusterqueues", "resourceflavors"):
        assert not lab.kube.custom.list_cluster_custom_object("kueue.x-k8s.io", "v1beta2", kind,
                                                              label_selector="kuberep.dev/owned-by=kuberep")["items"]

    # kueue -> default: the fail-closed pod webhook must be gone and pods creatable
    lab.use_scheduling_stack("default")
    assert not any(w.startswith("kueue-") for w in _webhooks(lab))
    assert not lab.kube.namespace_exists("kueue-system")
    lab.kube.core.create_namespaced_pod(WORKLOAD_NAMESPACE, {
        "metadata": {"generateName": "probe-"}, "spec": {"containers": [{"name": "c", "image": "x"}]}},
        dry_run="All")
    _assert_ok(lab.run("mixed-job-sizes", seed=7, smoke=True))


def test_compare_inputs_identical(lab: Lab):
    cmp = lab.compare(["default", "volcano", "kueue"], "homogeneous-batch", seed=3, smoke=True)
    ok, problems = cmp.comparable_inputs()
    assert ok, problems
    assert [r.stack for r in cmp.results] == ["default", "volcano", "kueue"]
    assert all(r.ok for r in cmp.results)
