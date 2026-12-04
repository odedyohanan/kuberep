"""Acceptance B (operator development) end to end on a real kind cluster - via the CLI and via Python.

Run: pytest -m integration tests/integration/test_operator_dev.py
Env: KUBEREP_IT_SUFFIX appends a suffix to the environment names (to avoid clashes on shared hosts).
Each test creates exactly one single-node kind cluster and always destroys it.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.integration

ROOT = Path(__file__).resolve().parents[2]
OPERATOR = ROOT / "examples" / "operator"
SUFFIX = os.environ.get("KUBEREP_IT_SUFFIX", "")


def _require_docker() -> None:
    for tool in ("docker", "kind", "kubectl"):
        if shutil.which(tool) is None:
            pytest.skip(f"{tool} not installed")
    if subprocess.run(["docker", "info"], capture_output=True).returncode != 0:
        pytest.skip("docker daemon not reachable")


def kuberep(*args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    proc = subprocess.run([sys.executable, "-m", "kuberep.cli", *args], capture_output=True, text=True, timeout=1200)
    if check and proc.returncode != 0:
        raise AssertionError(f"kuberep {' '.join(args)} -> {proc.returncode}\n{proc.stdout}\n{proc.stderr}")
    return proc


def cluster_exists(env: str) -> bool:
    out = subprocess.run(["kind", "get", "clusters"], capture_output=True, text=True).stdout.split()
    return f"kuberep-{env}" in out


def test_operator_dev_cli(tmp_path: Path) -> None:
    _require_docker()
    env = f"opdev-cli{SUFFIX}"
    results = tmp_path / "results"
    try:
        status = json.loads(kuberep("up", "operator-dev", "--name", env, "--json").stdout)
        assert status["status"] == "ready" and "image-loading" in status["capabilities"]
        kubeconfig = kuberep("kubeconfig", "-e", env).stdout.strip()

        rec = json.loads(kuberep("deploy", str(OPERATOR), "-e", env, "--json").stdout)
        assert rec["image"].startswith("kuberep.local/greeting-operator:sha-")
        assert rec["image_id"].startswith("sha256:") and len(rec["manifests_sha256"]) == 64
        assert "CustomResourceDefinition/greetings.demo.kuberep.dev" in rec["objects"]

        out = json.loads(kuberep("run", "--scenario", "controller-reconciliation", "-e", env,
                                 "--results", str(results), "--json").stdout)
        assert out["status"] == "succeeded", out.get("error")
        metrics = {m["name"]: m for m in out["metrics"]}
        assert metrics["reconcile_latency_s"]["provenance"] == "measured"
        assert metrics["reconcile_latency_s"]["value"]["count"] >= 3
        assert metrics["steps_passed"]["value"] == metrics["steps_total"]["value"]
        assert metrics["reconcile_count"]["value"] >= 4
        assert metrics["reconcile_error_count"]["value"] >= 1  # the induced invalid-spec failure
        run_dir = Path(out["directory"]).expanduser()
        assert list((run_dir / "logs").glob("greeting-operator-*.log"))
        deps = json.loads((run_dir / "dependency-versions.json").read_text())
        assert deps["deployed"][0]["manifests_sha256"] == rec["manifests_sha256"]

        assert kuberep("test", "-e", env, "--results", str(results)).returncode == 0
        bad = kuberep("test", "-e", env, "--results", str(results), "-p", "step_timeout_s=2", "-p",
                      "definition={resource: {apiVersion: v1, kind: ConfigMap, metadata: {name: x}}, "
                      "steps: [{name: never, action: wait, expect: [{fields: {data.k: v}}]}]}", check=False)
        assert bad.returncode == 1, bad.stdout + bad.stderr

        diag = tmp_path / "diag"
        kuberep("diagnostics", "-e", env, "--out", str(diag))
        assert (diag / "pods.txt").exists() and (diag / "events.txt").exists()

        kuberep("undeploy", "greeting-operator", "-e", env)
        crds = subprocess.run(["kubectl", "--kubeconfig", kubeconfig, "get", "crd", "-o", "name"],
                              capture_output=True, text=True, check=True).stdout
        assert "greetings.demo.kuberep.dev" not in crds
        leftovers = subprocess.run(["kubectl", "--kubeconfig", kubeconfig, "get", "greetings,configmaps", "-A",
                                    "-l", "kuberep.dev/owned-by=kuberep", "-o", "name"],
                                   capture_output=True, text=True).stdout.strip()
        assert leftovers == ""
    finally:
        kuberep("down", "-e", env, "-y", check=False)
    assert not cluster_exists(env)
    assert kuberep("status", "-e", env, check=False).returncode != 0


def test_operator_dev_python(tmp_path: Path) -> None:
    _require_docker()
    from kuberep import Lab
    from kuberep.errors import ExperimentError

    env = f"opdev-py{SUFFIX}"
    try:
        with Lab(profile="operator-dev", name=env, results_dir=tmp_path) as lab:
            rec = lab.deploy(OPERATOR)
            assert lab.kube.deployment_ready(rec["namespace"], "greeting-operator")
            result = lab.run(scenario="controller-reconciliation")
            result.assert_success()
            assert result.value("controller_recovery_s")["count"] == 1
            restart = lab.run("controller-restart-recovery")
            restart.assert_success()
            assert restart.value("catch_up_convergence_s")["count"] == 1
            assert all(r.ok for r in lab.test())
            failing = lab.run("controller-reconciliation", parameters={
                "step_timeout_s": 2,
                "definition": {"resource": {"apiVersion": "v1", "kind": "ConfigMap", "metadata": {"name": "x"}},
                               "steps": [{"name": "never", "action": "wait",
                                          "expect": [{"fields": {"data.k": "v"}}]}]}})
            with pytest.raises(ExperimentError, match="step 'never'"):
                failing.assert_success()
            assert (failing.directory / "diagnostics").is_dir()
    finally:
        kuberep("down", "-e", env, "-y", check=False)  # no-op if the Lab already destroyed it
    assert not cluster_exists(env)


def test_python_example_script(tmp_path: Path) -> None:
    _require_docker()
    env = f"opdev-ex{SUFFIX}"
    try:
        proc = subprocess.run([sys.executable, str(ROOT / "examples" / "python" / "operator_dev.py")],
                              capture_output=True, text=True, timeout=1200, cwd=tmp_path,
                              env={**os.environ, "KUBEREP_EXAMPLE_ENV": env})
        assert proc.returncode == 0, proc.stdout + proc.stderr
        assert "status=succeeded" in proc.stdout
    finally:
        kuberep("down", "-e", env, "-y", check=False)
    assert not cluster_exists(env)
