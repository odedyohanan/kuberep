"""Acceptance H - Failure handling (spec 32.H, 24 'no fabricated success', 25 'nonzero exit codes').

Invalid configuration, missing prerequisites, unsupported platform, unavailable container runtime,
failed component installation, failed readiness, experiment timeout, interrupted experiment,
cleanup after partial failure.
"""

from __future__ import annotations

import os
import signal
import subprocess
import time
from pathlib import Path

import pytest

from .conftest import (
    Kuberep,
    docker_containers,
    kuberep_bin,
    needs_docker,
    requires_profile,
    result_dirs,
    unique_env,
)

pytestmark = pytest.mark.acceptance

PROFILE = "scheduler-large-scale"


def _shim_dir(tmp_path: Path, tools: dict[str, str]) -> Path:
    """A PATH dir with fake tools (name -> shell body) + symlinks to real ones we still need."""
    d = tmp_path / "shimbin"
    d.mkdir(exist_ok=True)
    for name, body in tools.items():
        f = d / name
        f.write_text("#!/bin/sh\n" + body + "\n")
        f.chmod(0o755)
    return d


# ---------------------------------------------------------------------------------------------
# No cluster
# ---------------------------------------------------------------------------------------------


def test_h_invalid_configuration_exit_code(kuberep: Kuberep) -> None:
    f = kuberep.workdir / "x.yaml"
    f.write_text("apiVersion: kuberep.dev/v1alpha1\nkind: Experiment\nmetadata: {}\n")
    for cmd in (("validate", str(f)), ("run", str(f))):
        r = kuberep(*cmd)
        assert r.returncode == 2, r
        assert "Traceback" not in r.output


def test_h_run_experiment_yaml_with_conflicting_scenario_flag(kuberep: Kuberep) -> None:
    """`kuberep run exp.yaml --scenario other` is ambiguous: must be rejected, not silently ignored
    (and must not provision anything)."""
    f = kuberep.workdir / "e.yaml"
    f.write_text(
        "apiVersion: kuberep.dev/v1alpha1\nkind: Experiment\nmetadata: {name: conflict-i}\n"
        "environment: {profile: scheduler-large-scale, name: conflict-i}\n"
        "workload: {scenario: homogeneous-batch, parameters: {jobs: 1}}\n"
    )
    kuberep.created_envs.append("conflict-i")  # in case it does provision: teardown handles it
    r = kuberep("run", str(f), "--scenario", "does-not-exist", timeout=60)
    assert r.returncode == 2, f"conflicting experiment YAML + --scenario not rejected:\n{r}"


def test_h_missing_prerequisites_up_fails_fast(kuberep: Kuberep, tmp_path: Path) -> None:
    """No docker/kwokctl/kubectl on PATH: `up` must fail before provisioning with an actionable error."""
    kuberep.extra_env["PATH"] = str(_shim_dir(tmp_path, {}))
    name = unique_env("noprereq")
    kuberep.created_envs.append(name)
    r = kuberep("up", PROFILE, "--name", name, timeout=120)
    assert r.returncode != 0, r
    assert "Traceback" not in r.output, r
    low = r.output.lower()
    assert "docker" in low or "kwokctl" in low or "doctor" in low, f"error does not name the missing tool:\n{r}"
    assert not (kuberep.home / "envs" / name / "kubeconfig").exists()


def test_h_unavailable_container_runtime(kuberep: Kuberep, tmp_path: Path) -> None:
    """docker present but daemon down -> doctor not ok, up fails with a clear message, nothing created."""
    shim = _shim_dir(tmp_path, {"docker": 'echo "Cannot connect to the Docker daemon" >&2; exit 1'})
    real_path = os.environ.get("PATH", "")
    kuberep.extra_env["PATH"] = f"{shim}{os.pathsep}{real_path}"
    d = kuberep("doctor", "--json")
    assert d.returncode != 0, f"doctor ok with a dead container runtime:\n{d}"
    name = unique_env("nodocker")
    kuberep.created_envs.append(name)
    r = kuberep("up", PROFILE, "--name", name, timeout=120)
    assert r.returncode != 0 and "Traceback" not in r.output, r
    assert "docker" in r.output.lower()


def test_h_unsupported_platform_reported(kuberep: Kuberep) -> None:
    """doctor must say whether the host platform is validated; profiles must list validated platforms.
    Claiming a platform validated while every profile lists none is inconsistent (spec 41)."""
    d = kuberep("doctor", "--json").json()
    host_claim = d.get("host", {}).get("platform_validated")
    assert host_claim is not None, "doctor does not report platform validation"
    profiles = kuberep.ok("catalog", "list", "--json").json()
    validated = []
    for p in profiles:
        prof = kuberep.ok("catalog", "show", p["name"], "--json").json()
        validated += (prof.get("spec") or {}).get("platforms_validated") or []
    if host_claim:
        assert validated, "doctor claims platform_validated=true but no profile lists any validated platform"


def test_h_commands_without_env_fail_nonzero(kuberep: Kuberep) -> None:
    for args in (
        ("down", "-y"),
        ("reset",),
        ("run", "-s", "homogeneous-batch"),
        ("kubeconfig",),
        ("logs",),
        ("diagnostics",),
        ("stop",),
        ("start",),
        ("stack", "select", "default"),
        ("compare", "--stacks", "default", "-s", "homogeneous-batch"),
    ):
        r = kuberep(*args, timeout=60)
        assert r.returncode != 0, f"`kuberep {' '.join(args)}` succeeded without an env"
        assert "Traceback" not in r.output
        assert "hint" in r.output.lower() or "kuberep up" in r.output, f"no actionable hint: {r}"


def test_h_python_api_structured_exceptions(kuberep: Kuberep) -> None:
    r = kuberep.python(
        "import kuberep\n"
        "try:\n    kuberep.Lab('no-such-profile')\nexcept kuberep.KubeREPError as e:\n    print('OK', type(e).__name__)\n"  # noqa: E501
        "try:\n    kuberep.Lab('scheduler-large-scale').run('mixed-gpu-jobs')\n"
        "except kuberep.KubeREPError as e:\n    print('OK2', type(e).__name__)\n"
    )
    assert r.returncode == 0, r
    assert "OK " in r.stdout, r
    assert "OK2" in r.stdout, f"GPU scenario on CPU-only KWOK profile not rejected with KubeREPError:\n{r}"


# ---------------------------------------------------------------------------------------------
# With a cluster
# ---------------------------------------------------------------------------------------------


@needs_docker
@requires_profile(PROFILE)
def test_h_failed_readiness_cleans_up(kuberep: Kuberep) -> None:
    """Force a failure during `up` (impossible Kubernetes version) - no infra may remain."""
    name = unique_env("badver")
    r = kuberep.up(PROFILE, name, "--kubernetes-version", "v0.0.1", timeout=900)
    assert r.returncode != 0, r
    assert "Traceback" not in r.output
    assert not docker_containers(f"kuberep-{name}"), "partial failure left containers"


@needs_docker
@requires_profile(PROFILE)
def test_h_timeout_and_interrupt(kuberep: Kuberep) -> None:
    name = unique_env("tmo")
    r = kuberep.up(PROFILE, name, "-t", "fleet.count=2", timeout=900)
    assert r.returncode == 0, r

    # Experiment timeout: a run that cannot finish within the timeout must fail (non-zero) and
    # be recorded as timed out - never as success - and must clean its objects.
    out = kuberep.workdir / "tmo"
    r = kuberep(
        "run",
        "-e",
        name,
        "-s",
        "homogeneous-batch",
        "-p",
        "jobs=50",
        "--timeout",
        "3",
        "--results",
        str(out),
        timeout=600,
    )
    assert r.returncode != 0, f"timed-out experiment exited 0:\n{r}"
    dirs = result_dirs(out)
    assert dirs, "timed-out experiment left no artifacts (error details must be recorded)"
    summ = (dirs[-1] / "summary.json").read_text().lower()
    assert "timeout" in summ or "timed out" in summ or "timed_out" in summ, summ[:500]
    left = kuberep.kubectl_json(name, "get", "jobs,pods", "-A", "-l", "kuberep.dev/run")
    assert not left["items"], "timed-out run left objects"

    # Interrupted experiment: SIGINT mid-run -> non-zero, objects cleaned, env still usable.
    env = kuberep.environ()
    p = subprocess.Popen(
        [
            kuberep_bin(),
            "run",
            "-e",
            name,
            "-s",
            "homogeneous-batch",
            "-p",
            "jobs=40",
            "--results",
            str(kuberep.workdir / "int"),
        ],
        cwd=kuberep.workdir,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    time.sleep(8)
    p.send_signal(signal.SIGINT)
    try:
        so, se = p.communicate(timeout=300)
    except subprocess.TimeoutExpired:
        p.kill()
        so, se = p.communicate()
        pytest.fail("interrupted run did not exit within 300s")
    assert p.returncode != 0, "interrupted run exited 0"
    assert "Traceback" not in so + se, se[-2000:]
    time.sleep(3)
    left = kuberep.kubectl_json(name, "get", "jobs,pods", "-A", "-l", "kuberep.dev/run")
    assert not left["items"], "interrupted run left run-labelled objects"
    st = kuberep("status", "-e", name, "--json")
    assert st.returncode == 0 and "ready" in st.stdout.lower(), st


@needs_docker
@requires_profile("batch-scheduling")
def test_h_failed_component_installation(kuberep: Kuberep) -> None:
    """Installing an unknown component fails with exit != 0 and does not break the env."""
    name = unique_env("comp")
    r = kuberep.up("batch-scheduling", name, timeout=1200)
    assert r.returncode == 0, r
    r = kuberep("component", "install", "does-not-exist", "-e", name)
    assert r.returncode != 0 and "Traceback" not in r.output, r
    st = kuberep("status", "-e", name, "--json")
    assert st.returncode == 0, st
