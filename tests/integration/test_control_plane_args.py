"""Real-cluster test: profile ``control_plane_args`` reach the scheduler (about 1 min per backend).

Run: pytest -m integration tests/integration/test_control_plane_args.py
Needs docker, kwokctl and kind. The kind cases cover both kubeadm config versions kind writes
(v1beta3 below Kubernetes 1.36, v1beta4 from 1.36).
"""

from __future__ import annotations

import json

import pytest
import yaml

from kuberep import tools
from kuberep.lab import Lab

pytestmark = pytest.mark.integration

ARGS = {"kube-scheduler": {"kube-api-qps": "5000", "kube-api-burst": "10000"}}
WANT = {"--kube-api-qps=5000", "--kube-api-burst=10000"}


def _profile(tmp_path, monkeypatch, parent: str, **extra) -> None:
    proj = tmp_path / ".kuberep"
    (proj / "profiles").mkdir(parents=True)
    (proj / "profiles" / "cp-args.yaml").write_text(yaml.safe_dump({
        "apiVersion": "kuberep.dev/v1alpha1", "kind": "Profile", "metadata": {"name": "cp-args"},
        "spec": {"extends": parent, "control_plane_args": ARGS, **extra}}))
    monkeypatch.setenv("KUBEREP_PROJECT_DIR", str(proj))


def test_kwok_scheduler_gets_args(tmp_path, monkeypatch):
    _profile(tmp_path, monkeypatch, "scheduler-large-scale")
    lab = Lab("cp-args", name="it-cpargs-kwok", results_dir=tmp_path / "r",
              topology={"parameters": {"fleet.count": 1}}, persistent=False)
    with lab:
        name = f"kwok-{lab.state.cluster_name}-kube-scheduler"
        out = tools.run(["docker", "inspect", name, "--format", "{{json .Args}}"], quiet=True).stdout
        assert set(json.loads(out)) >= WANT


@pytest.mark.parametrize("version", ["v1.36.4", "v1.35.8"])
def test_kind_scheduler_gets_args(tmp_path, monkeypatch, version):
    _profile(tmp_path, monkeypatch, "operator-dev", kubernetes_version=version)
    lab = Lab("cp-args", name=f"it-cpargs-{version.replace('.', '-')}", results_dir=tmp_path / "r",
              persistent=False)
    with lab:
        pods = json.loads(lab.kube.kubectl("get", "pods", "-n", "kube-system", "-l", "component=kube-scheduler",
                                             "-o", "json").stdout)["items"]
        assert pods, "no kube-scheduler mirror pod"
        command = set(pods[0]["spec"]["containers"][0]["command"])
        assert command >= WANT
        # kind's own controller-manager args survive (a v1beta4 list patch must not replace them).
        cm = json.loads(lab.kube.kubectl("get", "pods", "-n", "kube-system", "-l",
                                           "component=kube-controller-manager", "-o", "json").stdout)["items"]
        assert "--enable-hostpath-provisioner=true" in cm[0]["spec"]["containers"][0]["command"]
