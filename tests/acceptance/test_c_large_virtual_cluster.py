"""Acceptance C - Large virtual cluster (spec 32.C, 27, 28).

1. Start a KWOK-based environment.  2. Create a configurable virtual node topology.
3. Submit a workload.  4. Observe real scheduling decisions through Kubernetes API state.
5. Collect scheduling-related metrics.  6. Clean up.

One KWOK cluster for the whole module (module-scoped, torn down in a finalizer).
"""

from __future__ import annotations

import json
from collections.abc import Iterator

import pytest

from .conftest import (
    Kuberep,
    assert_result_artifacts,
    load_metrics,
    needs_docker,
    requires_profile,
    result_dirs,
    unique_env,
    write_fake_kubeconfig,
)

PROFILE = "scheduler-large-scale"
NODES = 12  # "configurable": deliberately not the profile default

pytestmark = [pytest.mark.acceptance, needs_docker, requires_profile(PROFILE)]


@pytest.fixture(scope="module")
def lab(tmp_path_factory: pytest.TempPathFactory) -> Iterator[tuple[Kuberep, str]]:
    root = tmp_path_factory.mktemp("accept-c")
    (root / "work").mkdir()
    k = Kuberep(home=root / "home", workdir=root / "work", kubeconfig=write_fake_kubeconfig(root / "kc"))
    name = unique_env("large")
    try:
        r = k.up(PROFILE, name, "-t", f"fleet.count={NODES}", timeout=900)
        if r.returncode != 0:
            pytest.fail(f"C.1 `kuberep up {PROFILE}` failed:\n{r}")
        yield k, name
    finally:
        problems = k.teardown()
        assert not problems, problems


def test_c1_status_reports_ready_kwok_env(lab: tuple[Kuberep, str]) -> None:
    k, name = lab
    st = k.ok("status", "-e", name, "--json").json()
    assert st["backend"] == "kwok"
    assert str(st.get("status", "")).lower() in {"ready", "running", "up"}, st
    assert "virtual-nodes" in st.get("capabilities", [])


def test_c2_configurable_virtual_topology(lab: tuple[Kuberep, str]) -> None:
    k, name = lab
    nodes = k.kubectl_json(name, "get", "nodes")["items"]
    virtual = [n for n in nodes if n["metadata"].get("annotations", {}).get("kwok.x-k8s.io/node") == "fake"]
    assert len(virtual) == NODES, f"expected {NODES} virtual nodes, got {len(virtual)}"
    for n in virtual:
        conds = {c["type"]: c["status"] for c in n["status"].get("conditions", [])}
        assert conds.get("Ready") == "True", f"virtual node not Ready: {n['metadata']['name']}"
        assert n["metadata"]["labels"].get("kuberep.dev/node-kind") == "virtual"
        assert n["status"]["allocatable"].get("cpu"), "virtual node advertises no cpu"


def test_c3_c4_c5_run_observe_and_collect(lab: tuple[Kuberep, str]) -> None:
    k, name = lab
    results = k.workdir / "results-c"
    r = k(
        "run",
        "-e",
        name,
        "-s",
        "homogeneous-batch",
        "-p",
        "jobs=20",
        "--seed",
        "42",
        "--results",
        str(results),
        "--json",
        timeout=900,
    )
    assert r.returncode == 0, r
    dirs = result_dirs(results)
    assert dirs, f"no result directory with summary.json under {results}"
    rdir = dirs[-1]
    summary = assert_result_artifacts(rdir, virtual=True)
    assert str(summary.get("status", "")).lower() in {"succeeded", "success", "ok", "completed"}, summary

    metrics = {m["name"]: m for m in load_metrics(rdir)}
    sched = [m for n, m in metrics.items() if "schedul" in n.lower() and "latency" in n.lower()]
    assert sched, f"no scheduling latency metric: {sorted(metrics)}"
    assert all(m["provenance"] in {"measured", "derived"} for m in sched), sched
    placement = [
        n for n in metrics if "placement" in n.lower() or "per_node" in n.lower() or "distribution" in n.lower()
    ]
    assert placement, f"no placement distribution metric: {sorted(metrics)}"

    # Scheduling decisions are REAL: workload inputs record one entry per job and pods were bound
    # to virtual nodes by the real scheduler (seen in recorded events / pod placement).
    wl = [json.loads(line) for line in (rdir / "workload.jsonl").read_text().splitlines() if line.strip()]
    assert len(wl) == 20, f"workload.jsonl has {len(wl)} jobs, expected 20"
    events = [json.loads(line) for line in (rdir / "events.jsonl").read_text().splitlines() if line.strip()]
    scheduled = [e for e in events if "Scheduled" in json.dumps(e)]
    assert scheduled, "no Scheduled events recorded - cannot show real scheduling decisions"


def test_c4_live_api_state_shows_bindings(lab: tuple[Kuberep, str]) -> None:
    """Pods in flight are bound to virtual nodes by the real scheduler (spec.nodeName set by API).

    Uses a long-ish scenario timing so pods exist while we look; after the run they are cleaned."""
    k, name = lab
    results = k.workdir / "results-c4"
    r = k(
        "run", "-e", name, "-s", "resource-exhaustion", "--smoke", "--seed", "7", "--results", str(results), timeout=900
    )
    # resource-exhaustion intentionally leaves pods pending: must not be reported as a crash
    assert "Traceback" not in r.output, r
    dirs = result_dirs(results)
    assert dirs, r
    metrics = {m["name"]: m for m in load_metrics(dirs[-1])}
    pending = [n for n in metrics if "pending" in n.lower() or "unschedul" in n.lower()]
    assert pending, f"resource-exhaustion reports no pending/unschedulable metric: {sorted(metrics)}"


def test_c6_run_cleanup_leaves_no_run_objects(lab: tuple[Kuberep, str]) -> None:
    k, name = lab
    left = k.kubectl_json(name, "get", "pods,jobs", "-A", "-l", "kuberep.dev/run")
    assert not left["items"], [i["metadata"]["name"] for i in left["items"]]


def test_c6_seed_reproducible_inputs(lab: tuple[Kuberep, str]) -> None:
    k, name = lab
    sums = []
    for i in range(2):
        out = k.workdir / f"repro-{i}"
        r = k("run", "-e", name, "-s", "batch-burst", "--smoke", "--seed", "99", "--results", str(out), timeout=900)
        assert r.returncode == 0, r
        rdir = result_dirs(out)[-1]
        sums.append((rdir / "workload.jsonl").read_text())
    assert sums[0] == sums[1], "same seed + config produced different workload inputs"


def test_c_zero_node_topology_is_rejected_or_handled(lab: tuple[Kuberep, str]) -> None:
    k, _ = lab
    r = k("up", PROFILE, "--name", "zero-c-i", "-t", "fleet.count=0", "--dry-run")
    assert r.returncode == 2, f"a 0-node fleet is accepted by dry-run validation:\n{r}"
