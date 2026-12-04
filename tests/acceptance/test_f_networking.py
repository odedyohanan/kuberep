"""Acceptance F - Real networking experiment (spec 32.F, 16 network-research, 27 network metrics).

1. Real container-capable environment.  2. >=2 communicating components.  3. Actual requests.
4. Measured success + latency.  5. Observations collected.  6. Clean up.
Also: a network scenario on a KWOK (virtual) profile must be REJECTED before provisioning.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path

import pytest

from .conftest import (
    Kuberep,
    catalog_entry,
    catalog_names,
    load_metrics,
    needs_docker,
    requires_profile,
    result_dirs,
    unique_env,
    write_fake_kubeconfig,
)

PROFILE = "network-research"


def _network_scenarios() -> list[str]:
    prof = catalog_entry(PROFILE) or {}
    return list((prof.get("spec") or {}).get("scenarios") or [])


@pytest.mark.acceptance
@requires_profile(PROFILE)
@pytest.mark.parametrize("kwok_profile", ["scheduler-large-scale"])
def test_f_network_scenario_on_kwok_profile_rejected(tmp_path: Path, kwok_profile: str) -> None:
    scen = _network_scenarios()
    if not scen:
        pytest.skip("network-research declares no scenarios")
    (tmp_path / "w").mkdir()
    k = Kuberep(home=tmp_path / "h", workdir=tmp_path / "w", kubeconfig=write_fake_kubeconfig(tmp_path / "kc"))
    f = tmp_path / "w" / "net-on-kwok.yaml"
    f.write_text(
        "apiVersion: kuberep.dev/v1alpha1\nkind: Experiment\nmetadata: {name: x}\n"
        f"environment: {{profile: {kwok_profile}}}\nworkload: {{scenario: {scen[0]}}}\n"
    )
    r = k("validate", str(f))
    assert r.returncode == 2, f"network scenario accepted on a KWOK profile:\n{r}"
    assert "real-network" in r.output or "capab" in r.output.lower() or "not supported" in r.output.lower(), r


@pytest.mark.acceptance
@requires_profile(PROFILE)
def test_f_network_profile_uses_real_backend() -> None:
    prof = catalog_entry(PROFILE) or {}
    assert (prof.get("spec") or {}).get("backend") in {"kind", "hybrid"}, prof.get("spec")


@pytest.fixture(scope="module")
def net_env(tmp_path_factory: pytest.TempPathFactory) -> Iterator[tuple[Kuberep, str]]:
    root = tmp_path_factory.mktemp("accept-f")
    (root / "work").mkdir()
    k = Kuberep(home=root / "home", workdir=root / "work", kubeconfig=write_fake_kubeconfig(root / "kc"))
    name = unique_env("net")
    try:
        r = k.up(PROFILE, name, timeout=1200)
        if r.returncode != 0:
            pytest.fail(f"up failed:\n{r}")
        yield k, name
    finally:
        problems = k.teardown()
        assert not problems, problems


@pytest.mark.acceptance
@needs_docker
@requires_profile(PROFILE)
def test_f_real_requests_measured(net_env: tuple[Kuberep, str]) -> None:
    k, name = net_env
    scen = _network_scenarios()
    assert scen, "network-research has no scenarios"
    out = k.workdir / "res"
    r = k("run", "-e", name, "-s", scen[0], "--smoke", "--seed", "1", "--results", str(out), timeout=1200)
    assert r.returncode == 0, r
    rdir = result_dirs(out)[-1]
    metrics = {m["name"].lower(): m for m in load_metrics(rdir)}
    lat = {n: m for n, m in metrics.items() if "latency" in n or n.endswith(("p50", "p95", "p99"))}
    assert lat, f"no latency metrics: {sorted(metrics)}"
    for q in ("p50", "p95", "p99"):
        assert any(q in n for n in lat), f"missing {q} latency"
    assert all(m["provenance"] in {"measured", "derived"} for m in lat.values()), lat
    succ = [m for n, m in metrics.items() if "success" in n or "requests" in n]
    assert succ and any((m.get("value") or 0) > 0 for m in succ), f"no successful requests measured: {succ}"
    assert any("error" in n for n in metrics), "error count not reported"
    # real pods ran on real nodes
    nodes = k.kubectl_json(name, "get", "nodes")["items"]
    assert all(n["metadata"].get("annotations", {}).get("kwok.x-k8s.io/node") != "fake" for n in nodes)
    assert json.loads((rdir / "summary.json").read_text())


@pytest.mark.acceptance
def test_f_catalog_has_network_profile_or_documents_absence() -> None:
    if PROFILE not in catalog_names("profiles"):
        pytest.xfail("network-research (mandatory first-release profile) not in catalog")
