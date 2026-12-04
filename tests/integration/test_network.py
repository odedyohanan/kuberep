"""Acceptance F - real networking experiment on kind (creates a 3-node cluster; slow).

Run: KUBEREP_HOME=$PWD/.kuberep pytest -m integration tests/integration/test_network.py
Environment name defaults to ``net-it``; override with KUBEREP_IT_NET_ENV (e.g. a ``-f`` suffix).
"""

from __future__ import annotations

import os
import time

import pytest

pytestmark = pytest.mark.integration

ENV = os.environ.get("KUBEREP_IT_NET_ENV", "net-it")
# KUBEREP_IT_NET_SINGLE_NODE=1: control plane only (lighter; for VMs short on inotify instances).
SINGLE = os.environ.get("KUBEREP_IT_NET_SINGLE_NODE") == "1"


def _remaining(lab, run_id: str) -> list[str]:
    from kuberep.safety import RUN_LABEL, WORKLOAD_NAMESPACE

    proc = lab.kube.kubectl("get", "jobs,deployments,services,pods,configmaps", "-n", WORKLOAD_NAMESPACE,
                            "-l", f"{RUN_LABEL}={run_id}", "-o", "name", check=False)
    return proc.stdout.split()


def _wait_clean(lab, run_id: str, timeout: float = 90) -> list[str]:
    end = time.monotonic() + timeout
    left = _remaining(lab, run_id)
    while left and time.monotonic() < end:
        time.sleep(2)
        left = _remaining(lab, run_id)
    return left


@pytest.fixture(scope="module")
def lab(tmp_path_factory):
    from kuberep import Lab

    results = tmp_path_factory.mktemp("results")
    topo = {"parameters": {"worker-a.count": 0, "worker-b.count": 0}} if SINGLE else None
    lab = Lab("network-research", name=ENV, results_dir=results, topology=topo)
    lab.up()
    try:
        yield lab
    finally:
        lab.down()


def _v(result, name):
    m = result.metric(name)
    assert m is not None, name
    return m


def test_client_server_real_requests(lab):
    r = lab.run("client-server", smoke=True)
    assert r.ok, r.error
    total = _v(r, "requests_total")
    assert total.provenance == "measured" and total.value > 100
    assert _v(r, "requests_successful").value == total.value
    assert _v(r, "requests_failed").value == 0
    p50, p99 = _v(r, "latency_p50_ms"), _v(r, "latency_p99_ms")
    assert p50.provenance == "measured" and 0 < p50.value <= p99.value
    assert _v(r, "request_rate_actual_rps").value > 30
    assert (r.directory / "fortio.json").exists() and (r.directory / "events.jsonl").exists()
    assert _wait_clean(lab, r.id) == []


@pytest.mark.skipif(SINGLE, reason="cross-node placement needs two schedulable nodes")
def test_chain_cross_node(lab):
    r = lab.run("microservice-chain", smoke=True, parameters={"placement": "cross-node"})
    assert r.ok, r.error
    assert _v(r, "requests_failed").value == 0
    assert _v(r, "call_graph_services").value == 3
    assert _v(r, "hops_cross_node").value == 3  # client->svc0->svc1->svc2, every hop crosses nodes
    assert _v(r, "hops_same_node").value == 0
    assert _wait_clean(lab, r.id) == []


@pytest.fixture
def res_lab(tmp_path):
    """pod-kill-recovery belongs to the resilience-testing profile (profiles enforce their scenario lists).
    A control-plane-only variant is enough for a pod-level fault and keeps the second cluster small."""
    from kuberep import Lab

    lab = Lab("resilience-testing", name=f"{ENV}-res", results_dir=tmp_path,
              topology={"parameters": {"worker-a.count": 0, "worker-b.count": 0}})
    lab.up()
    try:
        yield lab
    finally:
        lab.down()


def test_pod_kill_recovery(res_lab):
    lab = res_lab
    r = lab.run("pod-kill-recovery", smoke=True)
    assert r.ok, r.error
    assert _v(r, "requests_failed_after_fault").value > 0
    rec = _v(r, "recovery_time_s")
    assert rec.provenance == "derived" and 0 < rec.value < 15
    assert _v(r, "replacement_ready_after_s").provenance == "measured"
    assert _wait_clean(lab, r.id) == []
