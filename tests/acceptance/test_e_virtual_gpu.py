"""Acceptance E - Virtual GPU experiment (spec 32.E, 16 gpu-scheduling, 27 metric correctness).

1. Heterogeneous virtual GPU nodes.  2. GPU-requesting workloads.  3. Observe scheduling and
pending workloads.  4. Placement and allocation data.  5. Fragmentation (where valid).
No physical GPU; GPU capacity must be labelled simulated/derived and never utilization.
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
    requires_scenario,
    result_dirs,
    unique_env,
    write_fake_kubeconfig,
)

PROFILE = "gpu-scheduling"

pytestmark = [pytest.mark.acceptance, needs_docker, requires_profile(PROFILE), requires_scenario("mixed-gpu-jobs")]


@pytest.fixture(scope="module")
def gpu_env(tmp_path_factory: pytest.TempPathFactory) -> Iterator[tuple[Kuberep, str]]:
    root = tmp_path_factory.mktemp("accept-e")
    (root / "work").mkdir()
    k = Kuberep(home=root / "home", workdir=root / "work", kubeconfig=write_fake_kubeconfig(root / "kc"))
    name = unique_env("gpu")
    try:
        r = k.up(PROFILE, name, "--stack", "default", timeout=1200)
        if r.returncode != 0:
            pytest.fail(f"up failed:\n{r}")
        yield k, name
    finally:
        problems = k.teardown()
        assert not problems, problems


def test_e1_heterogeneous_virtual_gpu_nodes(gpu_env: tuple[Kuberep, str]) -> None:
    k, name = gpu_env
    nodes = k.kubectl_json(name, "get", "nodes")["items"]
    gpu_nodes = [n for n in nodes if int(n["status"]["allocatable"].get("nvidia.com/gpu", "0")) > 0]
    assert gpu_nodes, "no node advertises nvidia.com/gpu"
    assert all(n["metadata"].get("annotations", {}).get("kwok.x-k8s.io/node") == "fake" for n in gpu_nodes), (
        "GPU capacity on a non-virtual node - would require a physical GPU"
    )
    sizes = {n["status"]["allocatable"]["nvidia.com/gpu"] for n in gpu_nodes}
    assert len(sizes) >= 2, f"GPU fleet is not heterogeneous: {sizes}"


@pytest.mark.parametrize("scenario", ["mixed-gpu-jobs", "gpu-fragmentation"])
def test_e2_to_e5_gpu_scenario(gpu_env: tuple[Kuberep, str], scenario: str) -> None:
    k, name = gpu_env
    out = k.workdir / f"res-{scenario}"
    r = k("run", "-e", name, "-s", scenario, "--smoke", "--seed", "42", "--results", str(out), timeout=1200)
    assert r.returncode == 0, r
    rdir = result_dirs(out)[-1]
    assert_result_artifacts(rdir, virtual=True)
    metrics = load_metrics(rdir)
    names = {m["name"].lower(): m for m in metrics}
    gpu = {n: m for n, m in names.items() if "gpu" in n}
    assert gpu, f"no GPU metrics: {sorted(names)}"
    for n, m in gpu.items():
        assert m["provenance"] != "measured" or "schedul" in n, f"GPU metric claims measurement: {m}"
        assert "utilization" not in n or m["provenance"] in {"unavailable"}, f"GPU utilization reported: {m}"
    assert any("alloc" in n for n in gpu), f"no GPU allocation metric: {sorted(gpu)}"
    if scenario == "gpu-fragmentation":
        assert any("frag" in n for n in gpu), f"no GPU fragmentation metric: {sorted(gpu)}"
    assert any("pending" in n or "unschedul" in n for n in names), "pending workloads not reported"
    assert any("placement" in n or "per_node" in n or "distribution" in n for n in names)
    # Simulated execution must be labelled as such somewhere a reader will see it
    summary_blob = json.dumps(json.loads((rdir / "summary.json").read_text())).lower()
    assert "simulat" in summary_blob, "summary does not state GPU capacity / completion is simulated"


def test_e_gpu_scenario_rejected_on_cpu_only_profile(tmp_path) -> None:  # type: ignore[no-untyped-def]
    (tmp_path / "w").mkdir()
    k = Kuberep(home=tmp_path / "h", workdir=tmp_path / "w", kubeconfig=write_fake_kubeconfig(tmp_path / "kc"))
    f = tmp_path / "w" / "x.yaml"
    f.write_text(
        "apiVersion: kuberep.dev/v1alpha1\nkind: Experiment\nmetadata: {name: x}\n"
        "environment: {profile: scheduler-large-scale}\nworkload: {scenario: mixed-gpu-jobs}\n"
    )
    r = k("validate", str(f))
    assert r.returncode == 2, r
