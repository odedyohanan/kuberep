"""Backend helpers, resource estimation/pre-flight and CLI failure paths (no clusters)."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from kuberep.backends import docker
from kuberep.backends.kind import DEFAULT_KUBERNETES_VERSION, KIND_NODE_IMAGES, node_image_for
from kuberep.backends.kwok import DEFAULT_KWOK_KUBE_VERSION, KwokBackend, normalize_version
from kuberep.config import NodePool, TopologySpec
from kuberep.errors import PrerequisiteError, SafetyError
from kuberep.resources import DockerCapacity, estimate, preflight, to_mib
from kuberep.state import EnvState


def test_kind_node_image_resolution() -> None:
    assert node_image_for(None) == KIND_NODE_IMAGES[DEFAULT_KUBERNETES_VERSION]
    assert "@sha256:" in node_image_for(None)
    assert node_image_for("1.35.8") == KIND_NODE_IMAGES["v1.35.8"]
    assert node_image_for("v1.34.0") == "kindest/node:v1.34.0"  # unknown -> unpinned
    assert node_image_for("my/registry:tag") == "my/registry:tag"


def test_kwok_version_normalisation(tmp_path: Path) -> None:
    assert normalize_version(None) is None
    assert normalize_version("1.35.5") == "v1.35.5"
    with pytest.raises(SafetyError):
        normalize_version("kindest/node:v1.35.5")
    st = EnvState(name="k", profile="p", backend="kwok", cluster_name="kuberep-k", kubeconfig=str(tmp_path / "kc"))
    b = KwokBackend(st, TopologySpec(pools=[]))
    assert b._env["KWOK_KUBE_VERSION"] == DEFAULT_KWOK_KUBE_VERSION
    b = KwokBackend(st, TopologySpec(pools=[]), "1.35.5")
    assert b._env["KWOK_KUBE_VERSION"] == "v1.35.5"
    assert b.container_label == "com.docker.compose.project=kwok-kuberep-k"


@pytest.mark.parametrize(("text", "expected"), [("0B", 0), ("1KiB", 1024), ("312.5MiB", 312.5 * 2**20),
                                                ("1.5GiB", 1.5 * 2**30), ("2kB", 2000)])
def test_parse_docker_sizes(text: str, expected: float) -> None:
    assert docker.parse_size(text) == pytest.approx(expected)


def test_to_mib() -> None:
    assert to_mib("1Gi") == 1024 and to_mib("512Mi") == 512 and to_mib("1G") == pytest.approx(953.67, 0.01)
    with pytest.raises(ValueError):
        to_mib("lots")


def test_estimate_uses_profile_resources_and_scales_with_nodes() -> None:
    fleet = TopologySpec(pools=[NodePool(name="f", count=200)])
    model = estimate("kwok", fleet)
    assert model is not None and model.basis.startswith("built-in")
    res = {"memory_base": "300Mi", "memory_per_virtual_node": "1Mi"}
    prof = estimate("kwok", fleet, res)
    assert prof is not None and prof.memory_mib == 500 and prof.basis == "profile resources"
    assert estimate("existing", fleet) is None
    three = TopologySpec(pools=[NodePool(name="a", kind="real", count=2)])
    assert estimate("kind", three).memory_mib > estimate("kind", TopologySpec(pools=[])).memory_mib


def test_preflight_decisions(monkeypatch: pytest.MonkeyPatch) -> None:
    topo = TopologySpec(pools=[NodePool(name="f", count=10)])
    big = DockerCapacity(total_mib=16000, used_mib=1000, cpus=8)
    assert preflight("kwok", topo, capacity=big)["result"] == "ok"
    full = DockerCapacity(total_mib=16000, used_mib=15900, cpus=8)
    with pytest.raises(PrerequisiteError, match="only .* MiB free") as ei:
        preflight("kwok", topo, capacity=full)
    assert "KUBEREP_SKIP_RESOURCE_CHECK" in (ei.value.hint or "")
    tiny = DockerCapacity(total_mib=100, used_mib=0, cpus=1)
    with pytest.raises(PrerequisiteError, match="in total"):
        preflight("kwok", topo, capacity=tiny)
    monkeypatch.setenv("KUBEREP_SKIP_RESOURCE_CHECK", "1")
    assert preflight("kwok", topo, capacity=full)["result"] == "insufficient-skipped"
    assert preflight("kwok", topo, probe=False)["result"] == "unknown"  # unknown capacity never blocks
    assert preflight("existing", topo)["result"] == "unknown"


def test_check_prerequisites_reports_unreachable_docker(monkeypatch: pytest.MonkeyPatch) -> None:
    from kuberep.backends import kind as kind_mod

    monkeypatch.setattr(kind_mod.tools, "require", lambda t: t)
    monkeypatch.setattr(docker, "info", lambda: None)
    monkeypatch.setenv("DOCKER_HOST", "unix:///nonexistent.sock")
    with pytest.raises(PrerequisiteError, match="not reachable.*nonexistent") as ei:
        kind_mod.KindBackend.check_prerequisites()
    assert ei.value.exit_code == 3


# --------------------------------------------------------------------------- CLI (subprocess)


def _cli(args: list[str], env: dict[str, str], cwd: Path | None = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run([sys.executable, "-m", "kuberep.cli", *args], capture_output=True, text=True,
                          env=env, cwd=cwd, timeout=120)


def test_cli_invalid_config_exit_2_with_field_paths(isolated_home: Path, tmp_path: Path) -> None:
    bad = tmp_path / "bad.yaml"
    bad.write_text("apiVersion: kuberep.dev/v1alpha1\nkind: Experiment\nmetadata: {name: x}\n"
                   "environment: {profile: scheduler-large-scale, backend: minikube}\nworkload: {}\n")
    proc = _cli(["validate", str(bad)], dict(os.environ))
    assert proc.returncode == 2, proc.stderr
    assert "environment.backend" in proc.stderr and "workload.scenario" in proc.stderr


def test_cli_missing_tool_exit_3(isolated_home: Path, tmp_path: Path) -> None:
    bindir = tmp_path / "bin"
    bindir.mkdir()
    for tool in ("docker", "kubectl"):  # everything except kind
        if shutil.which(tool):
            (bindir / tool).symlink_to(shutil.which(tool))
    env = {**os.environ, "PATH": str(bindir)}
    proc = _cli(["up", "infra-kind-single", "--name", "nokind"], env)
    assert proc.returncode == 3, proc.stderr
    assert "not found on PATH" in proc.stderr and "hint:" in proc.stderr
    if shutil.which("docker"):
        assert "'kind'" in proc.stderr


@pytest.mark.skipif(shutil.which("docker") is None or shutil.which("kwokctl") is None,
                    reason="docker/kwokctl CLIs not installed")
def test_cli_unreachable_docker_exit_3(isolated_home: Path) -> None:
    env = {**os.environ, "DOCKER_HOST": "unix:///nonexistent.sock"}
    env.pop("DOCKER_CONTEXT", None)
    proc = _cli(["up", "infra-kwok-small", "--name", "nodocker"], env)
    assert proc.returncode == 3, proc.stderr
    assert "not reachable" in proc.stderr and "DOCKER_HOST" in proc.stderr
    doc = _cli(["doctor", "--json"], env)
    assert doc.returncode == 3 and '"ok": false' in doc.stdout


def test_cli_destructive_commands_need_explicit_env(isolated_home: Path) -> None:
    for n in ("one", "two"):
        EnvState(name=n, profile="p", backend="kwok", cluster_name=f"kuberep-{n}", kubeconfig="k",
                 status="ready").save()
    for args in (["down"], ["reset"], ["component", "remove", "x"]):
        proc = _cli(args, dict(os.environ))
        assert proc.returncode == 2, (args, proc.stderr)
        assert "--env" in proc.stderr




def test_kwok_same_name_from_other_home_is_seen_and_never_destroyed(
    isolated_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """QA-003: container names are host-global, kwokctl's cluster list is per KUBEREP_HOME."""
    from types import SimpleNamespace

    from kuberep.backends import kwok as kwok_mod

    st = EnvState(name="twin", profile="p", backend="kwok", cluster_name="kuberep-twin", kubeconfig="kc")
    b = KwokBackend(st, TopologySpec(pools=[]))
    removed: list[list[str]] = []
    monkeypatch.setattr(kwok_mod.tools, "run", lambda *a, **k: SimpleNamespace(stdout="", returncode=0))
    monkeypatch.setattr(kwok_mod.docker, "containers", lambda label: ["kwok-kuberep-twin-etcd"])
    monkeypatch.setattr(kwok_mod.docker, "remove_containers", lambda names: removed.append(names))
    assert b.exists()  # visible although this home's kwokctl does not know it
    with pytest.raises(SafetyError, match="not created from this KUBEREP_HOME"):
        b.destroy()
    assert removed == []
