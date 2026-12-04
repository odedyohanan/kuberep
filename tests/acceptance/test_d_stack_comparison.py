"""Acceptance D - Scheduling stack comparison (spec 32.D, 20, 24 `lab.compare`, 25 `kuberep compare`).

Same topology, same seeded workload against default, Volcano and Kueue; results collected and a
comparison produced that (a) proves inputs were identical (workload checksum, topology) and
(b) explains semantic differences between the stacks. Identical outcomes are NOT required.
"""

from __future__ import annotations

import json
from collections.abc import Iterator

import pytest

from .conftest import (
    Kuberep,
    assert_result_artifacts,
    needs_docker,
    requires_profile,
    requires_stack,
    result_dirs,
    unique_env,
    write_fake_kubeconfig,
)

PROFILE = "batch-scheduling"
STACKS = ["default", "volcano", "kueue"]
SCENARIO = "batch-burst"

pytestmark = [pytest.mark.acceptance, needs_docker, requires_profile(PROFILE), requires_stack(*STACKS)]


@pytest.fixture(scope="module")
def comparison(tmp_path_factory: pytest.TempPathFactory) -> Iterator[tuple[Kuberep, str, dict]]:
    root = tmp_path_factory.mktemp("accept-d")
    (root / "work").mkdir()
    k = Kuberep(home=root / "home", workdir=root / "work", kubeconfig=write_fake_kubeconfig(root / "kc"))
    name = unique_env("cmp")
    try:
        r = k.up(PROFILE, name, timeout=1200)
        if r.returncode != 0:
            pytest.fail(f"up failed:\n{r}")
        out = k.workdir / "results"
        r = k(
            "compare",
            "-e",
            name,
            "--stacks",
            ",".join(STACKS),
            "-s",
            SCENARIO,
            "--smoke",
            "--seed",
            "42",
            "--results",
            str(out),
            "--json",
            timeout=3600,
        )
        assert r.returncode == 0, r
        yield k, name, r.json()
    finally:
        problems = k.teardown()
        assert not problems, problems


def test_d_every_stack_ran_and_produced_artifacts(comparison: tuple[Kuberep, str, dict]) -> None:
    k, _, data = comparison
    blob = json.dumps(data)
    for s in STACKS:
        assert s in blob, f"stack {s} missing from comparison"
    dirs = result_dirs(k.workdir / "results")
    assert len(dirs) >= len(STACKS), f"expected >= {len(STACKS)} result dirs, got {len(dirs)}"
    for d in dirs:
        assert_result_artifacts(d, virtual=True)


def test_d_inputs_are_identical_across_stacks(comparison: tuple[Kuberep, str, dict]) -> None:
    k, _, data = comparison
    blob = json.dumps(data).lower()
    assert "comparable" in blob or "checksum" in blob, "comparison does not state input comparability"
    workloads = {}
    for d in result_dirs(k.workdir / "results"):
        summ = json.loads((d / "summary.json").read_text())
        stack = summ.get("stack") or summ.get("inputs", {}).get("stack")
        # Canonical inputs must match. Native renderings may differ, so compare per-job canonical fields.
        jobs = [json.loads(line) for line in (d / "workload.jsonl").read_text().splitlines() if line.strip()]
        canon = [
            {
                key: j.get(key)
                for key in ("name", "arrival", "arrival_s", "pods", "replicas", "requests", "duration", "duration_s")
            }
            for j in jobs
        ]
        workloads[stack] = json.dumps(canon, sort_keys=True)
    assert len(set(workloads.values())) == 1, f"workload inputs differ across stacks: {list(workloads)}"


def test_d_semantic_differences_explained(comparison: tuple[Kuberep, str, dict]) -> None:
    _, _, data = comparison
    blob = json.dumps(data).lower()
    assert "gang" in blob, "comparison does not explain gang-scheduling semantics"
    assert "admission" in blob or "queue" in blob, "comparison does not explain admission/queueing semantics"


def test_d_switch_strategy_recorded(comparison: tuple[Kuberep, str, dict]) -> None:
    k, _, _ = comparison
    for d in result_dirs(k.workdir / "results"):
        blob = (d / "summary.json").read_text() + "".join(p.read_text() for p in d.glob("*.yaml"))
        assert "in-place" in blob or "recreate" in blob, f"switch strategy not recorded in {d.name}"


def test_d_unknown_stack_in_compare_rejected_before_running(comparison: tuple[Kuberep, str, dict]) -> None:
    k, name, _ = comparison
    r = k("compare", "-e", name, "--stacks", "default,not-a-stack", "-s", SCENARIO, "--smoke", timeout=300)
    assert r.returncode == 2, r
    assert "not-a-stack" in r.output
