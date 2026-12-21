"""Profile ``spec.control_plane_args``: validation, inheritance and how each backend applies it."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml
from pydantic import ValidationError

from kuberep.backends import kwok as kwok_mod
from kuberep.backends.hybrid import HybridBackend
from kuberep.backends.kind import KindBackend, kubeadm_arg_patches
from kuberep.backends.kwok import KwokBackend
from kuberep.catalog import Catalog
from kuberep.config import NodePool, ProfileSpec, TopologySpec
from kuberep.errors import SafetyError
from kuberep.state import EnvState

QPS = {"kube-scheduler": {"kube-api-qps": "5000", "kube-api-burst": "10000"}}


def _spec(args: Any) -> ProfileSpec:
    return ProfileSpec(backend="kwok", topology={"profile": "tiny"}, control_plane_args=args)


def test_values_become_strings() -> None:
    spec = _spec({"kube-scheduler": {"kube-api-qps": 5000, "profiling": True}})
    assert spec.control_plane_args == {"kube-scheduler": {"kube-api-qps": "5000", "profiling": "true"}}


@pytest.mark.parametrize("args, message", [
    ({"etcd": {"x": "1"}}, "unknown component"),
    ({"kube-scheduler": {"--kube-api-qps": "1"}}, "bare flag name"),
    ({"kube-scheduler": {"kubeconfig": "/x"}}, "set by KubeREP"),
    ({"kube-scheduler": {"v": ["a"]}}, "string or a number"),
    ({"kube-scheduler": {"v": "1\n2"}}, "one line"),
    ({"kube-scheduler": "qps=1"}, "map flag names"),
])
def test_invalid_args_are_rejected(args: dict, message: str) -> None:
    with pytest.raises(ValidationError, match=message):
        _spec(args)


def test_child_profile_merges_args(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("KUBEREP_CATALOG_PATH", raising=False)
    proj = tmp_path / ".kuberep"
    (proj / "profiles").mkdir(parents=True)
    monkeypatch.setenv("KUBEREP_PROJECT_DIR", str(proj))
    for name, spec in [("parent", {"extends": "scheduler-large-scale", "control_plane_args": QPS}),
                       ("child", {"extends": "parent",
                                  "control_plane_args": {"kube-scheduler": {"kube-api-qps": "800"},
                                                         "kube-apiserver": {"max-requests-inflight": "800"}}})]:
        doc = {"apiVersion": "kuberep.dev/v1alpha1", "kind": "Profile", "metadata": {"name": name}, "spec": spec}
        (proj / "profiles" / f"{name}.yaml").write_text(yaml.safe_dump(doc))
    child = Catalog.load().profile("child")
    assert child.spec.control_plane_args == {
        "kube-scheduler": {"kube-api-qps": "800", "kube-api-burst": "10000"},
        "kube-apiserver": {"max-requests-inflight": "800"},
    }


def _state(backend: str, args: dict) -> EnvState:
    return EnvState(name="cp", profile="p", backend=backend, cluster_name="kuberep-cp", kubeconfig="kc",
                    effective_profile={"control_plane_args": args})


def test_kwok_passes_extra_args(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    st = _state("kwok", QPS)
    st.kubeconfig = str(tmp_path / "kc")
    b = KwokBackend(st, TopologySpec(pools=[]))
    calls: list[tuple[str, ...]] = []
    monkeypatch.setattr(KwokBackend, "exists", lambda self: False)
    monkeypatch.setattr(kwok_mod.docker, "free_host_port", lambda: 32000)
    monkeypatch.setattr(kwok_mod, "write_loopback_docker_shim", lambda d: None)
    monkeypatch.setattr(KwokBackend, "_kwokctl", lambda self, *a, **k: calls.append(a))
    monkeypatch.setattr(KwokBackend, "_scratch_kubeconfig", str(tmp_path / "scratch"))
    monkeypatch.setattr(type(st), "dir", property(lambda self: tmp_path), raising=False)
    with pytest.raises(SafetyError, match="did not produce a cluster kubeconfig"):
        b.create()
    args = list(calls[0])
    pairs = [args[i + 1] for i, a in enumerate(args) if a == "--extra-args"]
    assert pairs == ["kube-scheduler=kube-api-burst=10000", "kube-scheduler=kube-api-qps=5000"]


def test_kwok_without_args_adds_nothing() -> None:
    assert KwokBackend(_state("kwok", {}), TopologySpec(pools=[])).control_plane_args == {}


def test_kubeadm_patches_cover_both_config_versions() -> None:
    patches = kubeadm_arg_patches({**QPS, "kube-apiserver": {"max-requests-inflight": "800"}})
    v3 = yaml.safe_load(patches["kubeadmConfigPatches"][0])
    assert v3["apiVersion"] == "kubeadm.k8s.io/v1beta3"
    assert v3["scheduler"]["extraArgs"] == {"kube-api-burst": "10000", "kube-api-qps": "5000"}
    assert v3["apiServer"]["extraArgs"] == {"max-requests-inflight": "800"}
    (v4,) = patches["kubeadmConfigPatchesJSON6902"]
    assert (v4["group"], v4["version"], v4["kind"]) == ("kubeadm.k8s.io", "v1beta4", "ClusterConfiguration")
    ops = yaml.safe_load(v4["patch"])
    # kind's own apiServer args are kept (append); the scheduler list is empty in kind's template.
    assert {"op": "add", "path": "/apiServer/extraArgs/-",
            "value": {"name": "max-requests-inflight", "value": "800"}} in ops
    assert {"op": "add", "path": "/scheduler/extraArgs",
            "value": [{"name": "kube-api-burst", "value": "10000"},
                      {"name": "kube-api-qps", "value": "5000"}]} in ops
    assert kubeadm_arg_patches({}) == {}


@pytest.mark.parametrize("cls", [KindBackend, HybridBackend])
def test_kind_config_carries_patches(cls: type) -> None:
    topo = TopologySpec(pools=[NodePool(name="v", kind="virtual", count=1)])
    cfg = cls(_state(cls.NAME, QPS), topo).cluster_config()
    assert "kubeadmConfigPatches" in cfg and "kubeadmConfigPatchesJSON6902" in cfg
    plain = cls(_state(cls.NAME, {}), topo).cluster_config()
    assert "kubeadmConfigPatches" not in plain
