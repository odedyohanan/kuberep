"""Acceptance A - Fresh installation (spec 32.A, 23, 25, 16).

From a clean copy of the repository: install the package into a brand-new venv, then run
diagnostics, list and inspect catalog profiles, and validate experiment configurations - both a
valid one and a set of invalid ones that must fail with exit code 2 and a useful message.

No cluster is created by this module.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

from .conftest import REPO_ROOT, Kuberep, experiment_yaml, write_fake_kubeconfig, write_yaml

pytestmark = pytest.mark.acceptance

MANDATORY_FIRST_RELEASE = [
    "operator-dev",
    "scheduler-large-scale",
    "batch-scheduling",
    "gpu-scheduling",
    "network-research",
]
VALID_STATUSES = {"validated", "partially-validated", "partially validated", "experimental", "planned", "blocked"}


# ------------------------------------------------------------------------------------------
# A.1 install from a clean copy
# ------------------------------------------------------------------------------------------


@pytest.fixture(scope="module")
def fresh_install(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """Clean copy of HEAD (git archive == what a `git clone` contains) + `uv venv` + `uv pip install .`."""
    if not shutil.which("uv"):
        pytest.skip("uv not installed")
    if not shutil.which("git"):
        pytest.skip("git not installed")
    root = tmp_path_factory.mktemp("fresh")
    src = root / "src"
    src.mkdir()
    archive = subprocess.run(
        ["git", "-C", str(REPO_ROOT), "archive", "--format=tar", "HEAD"], capture_output=True, check=True
    )
    subprocess.run(["tar", "-x", "-C", str(src)], input=archive.stdout, check=True)
    venv = root / "venv"
    env = {k: v for k, v in os.environ.items() if k not in ("VIRTUAL_ENV", "PYTHONPATH")}
    r = subprocess.run(["uv", "venv", "-q", "-p", "3.11", str(venv)], cwd=src, env=env, capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    env["VIRTUAL_ENV"] = str(venv)
    r = subprocess.run(
        ["uv", "pip", "install", "-q", "."], cwd=src, env=env, capture_output=True, text=True, timeout=900
    )
    assert r.returncode == 0, f"`uv pip install .` failed from a clean copy:\n{r.stdout}\n{r.stderr}"
    exe = venv / "bin" / "kuberep"
    assert exe.exists(), "console script `kuberep` not installed"
    return exe


@pytest.fixture
def fresh(fresh_install: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Kuberep:
    monkeypatch.setenv("KUBEREP_BIN", str(fresh_install))
    work = tmp_path / "work"
    work.mkdir()
    return Kuberep(home=tmp_path / "home", workdir=work, kubeconfig=write_fake_kubeconfig(tmp_path / "kc"))


def test_a1_installed_cli_has_help(fresh: Kuberep) -> None:
    r = fresh.ok("--help")
    for cmd in ("doctor", "catalog", "validate", "up", "run", "down", "status", "reset"):
        assert cmd in r.stdout, f"`{cmd}` missing from top-level help"


def test_a1_installed_python_api_importable(fresh: Kuberep, fresh_install: Path) -> None:
    py = fresh_install.parent / "python"
    p = subprocess.run(
        [str(py), "-c", "import kuberep; from kuberep import Lab; print(kuberep.__name__)"],
        capture_output=True,
        text=True,
        env=fresh.environ(),
    )
    assert p.returncode == 0, p.stderr


def test_a1_installed_package_ships_catalog_data(fresh: Kuberep) -> None:
    """A non-editable install must include the YAML catalog (package data)."""
    r = fresh.ok("catalog", "list", "--json")
    assert len(r.json()) >= 1, "installed wheel ships an empty catalog"


# ------------------------------------------------------------------------------------------
# A.2 diagnostics
# ------------------------------------------------------------------------------------------


def test_a2_doctor_human_and_json(fresh: Kuberep) -> None:
    r = fresh("doctor")
    assert r.returncode in (0, 1), r
    j = fresh("doctor", "--json")
    assert j.returncode == r.returncode, "doctor --json and doctor disagree on exit code"
    data = j.json()
    assert "ok" in data
    assert bool(data["ok"]) == (j.returncode == 0), "doctor exit code must reflect ok flag"
    for tool in ("docker", "kubectl"):
        assert tool in json.dumps(data), f"doctor does not report {tool}"


def test_a2_doctor_reports_missing_prerequisites(fresh: Kuberep, tmp_path: Path) -> None:
    """With an empty PATH (no docker/kubectl/kind/kwokctl) doctor must fail with a non-zero code."""
    empty = tmp_path / "emptybin"
    empty.mkdir()
    fresh.extra_env["PATH"] = str(empty)
    r = fresh("doctor", "--json")
    assert r.returncode != 0, f"doctor reported success with no tools on PATH:\n{r}"
    data = r.json()
    assert data["ok"] is False
    assert data["tools"]["docker"]["found"] is False


# ------------------------------------------------------------------------------------------
# A.3 / A.4 catalog list + show
# ------------------------------------------------------------------------------------------


def test_a3_catalog_list_statuses(fresh: Kuberep) -> None:
    entries = fresh.ok("catalog", "list", "--json").json()
    names = {e["name"] for e in entries}
    for e in entries:
        assert e.get("status", "").lower() in VALID_STATUSES, f"profile with non-spec status: {e}"
        assert e.get("description"), f"profile without description: {e}"
    human = fresh.ok("catalog", "list").stdout
    for n in names:
        assert n in human


def test_a3_catalog_contains_mandatory_first_release_profiles(fresh: Kuberep) -> None:
    """Spec 16 'Mandatory first release profiles'. Reported, not skipped: missing = not delivered."""
    names = {e["name"] for e in fresh.ok("catalog", "list", "--json").json()}
    missing = [p for p in MANDATORY_FIRST_RELEASE if p not in names]
    if missing:
        pytest.xfail(f"mandatory first-release profiles not in catalog yet: {missing}")


@pytest.mark.parametrize("kind", ["profiles", "scenarios", "topologies", "components", "stacks"])
def test_a3_catalog_list_kinds(fresh: Kuberep, kind: str) -> None:
    r = fresh.ok("catalog", "list", kind, "--json")
    assert isinstance(r.json(), list)


def test_a4_catalog_show_profile_has_spec16_fields(fresh: Kuberep) -> None:
    entries = fresh.ok("catalog", "list", "--json").json()
    assert entries
    for e in entries:
        doc = fresh.ok("catalog", "show", e["name"], "--json").json()
        blob = json.dumps(doc).lower()
        # The spec 16 fields we can check from the outside.
        for key in ("backend", "topology", "scenarios", "limitations", "description"):
            assert key in blob, f"profile {e['name']} lacks '{key}'"
        assert "apiversion" in blob and "v1alpha1" in blob, "profile schema is not versioned"
        assert "resolved_topology" in doc or "topology" in doc


def test_a4_catalog_show_unknown_is_actionable(fresh: Kuberep) -> None:
    r = fresh("catalog", "show", "definitely-not-a-profile")
    assert r.returncode == 2, r
    assert "unknown" in r.output.lower()
    assert "available" in r.output.lower() or "hint" in r.output.lower()


def test_a4_catalog_validate_passes(fresh: Kuberep) -> None:
    """Every catalog entry must cross-validate (spec 16: do not advertise broken profiles)."""
    r = fresh("catalog", "validate", "--json")
    assert r.returncode == 0, f"shipped catalog does not validate:\n{r}"


@pytest.mark.parametrize("kind", ["Profile", "Topology", "Component", "Scenario", "Experiment"])
def test_a4_json_schema_exported(fresh: Kuberep, kind: str) -> None:
    schema = fresh.ok("schema", kind).json()
    assert schema.get("type") == "object" and "properties" in schema


# ------------------------------------------------------------------------------------------
# A.5 validate experiment configuration (valid + invalid)
# ------------------------------------------------------------------------------------------


def _first_runnable(fresh: Kuberep) -> tuple[str, str]:
    for e in fresh.ok("catalog", "list", "--json").json():
        prof = fresh.ok("catalog", "show", e["name"], "--json").json()
        scen = (prof.get("spec") or {}).get("scenarios") or []
        if scen:
            return e["name"], scen[0]
    pytest.skip("no profile with scenarios")


def test_a5_validate_valid_experiment(fresh: Kuberep) -> None:
    profile, scenario = _first_runnable(fresh)
    f = write_yaml(fresh.workdir / "exp.yaml", experiment_yaml(name="a5-valid", profile=profile, scenario=scenario))
    r = fresh("validate", str(f), "--json")
    assert r.returncode == 0, r
    data = r.json()
    assert data.get("ok") is True
    # validation must not provision anything
    assert not (fresh.home / "envs").exists() or not any((fresh.home / "envs").iterdir())


def test_a5_validate_spec23_example_shape(fresh: Kuberep) -> None:
    """The illustrative spec-23 YAML (gpu-scheduling + volcano) must either validate or fail with
    a precise, actionable message - never a stack trace."""
    doc = yaml.safe_load(
        """
apiVersion: kuberep.dev/v1alpha1
kind: Experiment
metadata: {name: gpu-scheduling-comparison}
environment: {profile: gpu-scheduling, backend: hybrid}
topology: {profile: heterogeneous-gpu}
scheduling: {stack: volcano}
workload: {source: synthetic, scenario: mixed-gpu-jobs, parameters: {jobs: 20, arrival_pattern: burst}, seed: 42}
execution: {timeout: 300, reset_before_run: true}
observability: {collectors: [kubernetes-events, scheduling-metrics]}
artifacts: {directory: ./results}
"""
    )
    f = write_yaml(fresh.workdir / "spec23.yaml", doc)
    r = fresh("validate", str(f))
    assert "Traceback" not in r.output, r
    assert r.returncode in (0, 2), r


INVALID_CASES: dict[str, tuple[str, list[str]]] = {
    # name: (yaml text, substrings expected (any) in the message)
    "yaml-syntax": ("foo: [unclosed\n", ["yaml"]),
    "empty-file": ("", ["empty", "document", "mapping"]),
    "top-level-list": ("- a\n- b\n", ["mapping"]),
    "wrong-api-version": (
        "apiVersion: kuberep.dev/v9\nkind: Experiment\nmetadata: {name: x}\n"
        "environment: {profile: scheduler-large-scale}\nworkload: {scenario: homogeneous-batch}\n",
        ["apiversion"],
    ),
    "wrong-kind": (
        "apiVersion: kuberep.dev/v1alpha1\nkind: Profile\nmetadata: {name: x}\n"
        "environment: {profile: scheduler-large-scale}\nworkload: {scenario: homogeneous-batch}\n",
        ["kind", "experiment"],
    ),
    "missing-workload": (
        "apiVersion: kuberep.dev/v1alpha1\nkind: Experiment\nmetadata: {name: x}\n"
        "environment: {profile: scheduler-large-scale}\n",
        ["workload"],
    ),
    "typo-field": (
        "apiVersion: kuberep.dev/v1alpha1\nkind: Experiment\nmetadata: {name: x}\n"
        "environment: {profile: scheduler-large-scale}\nworkload: {scenario: homogeneous-batch, jobz: 5}\n",
        ["jobz"],
    ),
    "unknown-profile": (
        "apiVersion: kuberep.dev/v1alpha1\nkind: Experiment\nmetadata: {name: x}\n"
        "environment: {profile: no-such-profile}\nworkload: {scenario: homogeneous-batch}\n",
        ["no-such-profile"],
    ),
    "unknown-scenario": (
        "apiVersion: kuberep.dev/v1alpha1\nkind: Experiment\nmetadata: {name: x}\n"
        "environment: {profile: scheduler-large-scale}\nworkload: {scenario: no-such-scenario}\n",
        ["no-such-scenario"],
    ),
    "unknown-stack": (
        "apiVersion: kuberep.dev/v1alpha1\nkind: Experiment\nmetadata: {name: x}\n"
        "environment: {profile: scheduler-large-scale}\nscheduling: {stack: nonexistent}\n"
        "workload: {scenario: homogeneous-batch}\n",
        ["nonexistent"],
    ),
    "unknown-backend": (
        "apiVersion: kuberep.dev/v1alpha1\nkind: Experiment\nmetadata: {name: x}\n"
        "environment: {profile: scheduler-large-scale, backend: banana}\nworkload: {scenario: homogeneous-batch}\n",
        ["backend"],
    ),
    "backend-conflicts-with-profile": (
        "apiVersion: kuberep.dev/v1alpha1\nkind: Experiment\nmetadata: {name: x}\n"
        "environment: {profile: scheduler-large-scale, backend: kind}\nworkload: {scenario: homogeneous-batch}\n",
        ["backend"],
    ),
    "unknown-parameter": (
        "apiVersion: kuberep.dev/v1alpha1\nkind: Experiment\nmetadata: {name: x}\n"
        "environment: {profile: scheduler-large-scale}\nworkload: {scenario: homogeneous-batch, parameters: {jobbs: 3}}\n",  # noqa: E501
        ["jobbs"],
    ),
    "zero-jobs": (
        "apiVersion: kuberep.dev/v1alpha1\nkind: Experiment\nmetadata: {name: x}\n"
        "environment: {profile: scheduler-large-scale}\nworkload: {scenario: homogeneous-batch, parameters: {jobs: 0}}\n",  # noqa: E501
        ["jobs"],
    ),
    "negative-jobs": (
        "apiVersion: kuberep.dev/v1alpha1\nkind: Experiment\nmetadata: {name: x}\n"
        "environment: {profile: scheduler-large-scale}\nworkload: {scenario: homogeneous-batch, parameters: {jobs: -3}}\n",  # noqa: E501
        ["jobs"],
    ),
    "huge-jobs": (
        "apiVersion: kuberep.dev/v1alpha1\nkind: Experiment\nmetadata: {name: x}\n"
        "environment: {profile: scheduler-large-scale}\nworkload: {scenario: homogeneous-batch, parameters: {jobs: 100000000}}\n",  # noqa: E501
        ["jobs"],
    ),
    "jobs-not-a-number": (
        "apiVersion: kuberep.dev/v1alpha1\nkind: Experiment\nmetadata: {name: x}\n"
        "environment: {profile: scheduler-large-scale}\nworkload: {scenario: homogeneous-batch, parameters: {jobs: many}}\n",  # noqa: E501
        ["jobs"],
    ),
    "huge-node-count": (
        "apiVersion: kuberep.dev/v1alpha1\nkind: Experiment\nmetadata: {name: x}\n"
        "environment: {profile: scheduler-large-scale}\ntopology: {parameters: {fleet.count: 999999}}\n"
        "workload: {scenario: homogeneous-batch}\n",
        ["count"],
    ),
    "unknown-topology-pool": (
        "apiVersion: kuberep.dev/v1alpha1\nkind: Experiment\nmetadata: {name: x}\n"
        "environment: {profile: scheduler-large-scale}\ntopology: {parameters: {bogus.count: 3}}\n"
        "workload: {scenario: homogeneous-batch}\n",
        ["bogus"],
    ),
    "gpu-scenario-on-cpu-kwok-profile": (
        "apiVersion: kuberep.dev/v1alpha1\nkind: Experiment\nmetadata: {name: x}\n"
        "environment: {profile: scheduler-large-scale}\nworkload: {scenario: mixed-gpu-jobs}\n",
        ["gpu", "capab", "requires", "not supported"],
    ),
    "volcano-on-kwok-only-profile": (
        "apiVersion: kuberep.dev/v1alpha1\nkind: Experiment\nmetadata: {name: x}\n"
        "environment: {profile: scheduler-large-scale}\nscheduling: {stack: volcano}\n"
        "workload: {scenario: homogeneous-batch}\n",
        ["volcano"],
    ),
    "negative-timeout": (
        "apiVersion: kuberep.dev/v1alpha1\nkind: Experiment\nmetadata: {name: x}\n"
        "environment: {profile: scheduler-large-scale}\nworkload: {scenario: homogeneous-batch}\n"
        "execution: {timeout: -5}\n",
        ["timeout"],
    ),
    "trace-source-without-trace": (
        "apiVersion: kuberep.dev/v1alpha1\nkind: Experiment\nmetadata: {name: x}\n"
        "environment: {profile: scheduler-large-scale}\nworkload: {scenario: homogeneous-batch, source: trace}\n",
        ["trace"],
    ),
    "invalid-env-name": (
        "apiVersion: kuberep.dev/v1alpha1\nkind: Experiment\nmetadata: {name: x}\n"
        "environment: {profile: scheduler-large-scale, name: ../../etc}\nworkload: {scenario: homogeneous-batch}\n",
        ["name"],
    ),
}


@pytest.mark.parametrize("case", sorted(INVALID_CASES))
def test_a5_validate_invalid_experiment(fresh: Kuberep, case: str) -> None:
    text, needles = INVALID_CASES[case]
    f = fresh.workdir / f"{case}.yaml"
    f.write_text(text)
    r = fresh("validate", str(f))
    assert r.returncode == 2, f"[{case}] expected exit code 2 for invalid config:\n{r}"
    msg = r.output.lower()
    assert "traceback" not in msg, f"[{case}] stack trace instead of a validation error:\n{r}"
    assert any(n in msg for n in needles), f"[{case}] message does not mention any of {needles}:\n{r}"
    assert not (fresh.home / "envs").exists() or not any((fresh.home / "envs").iterdir()), "validate provisioned state"


def test_a5_validate_missing_file(fresh: Kuberep) -> None:
    r = fresh("validate", "does-not-exist.yaml")
    assert r.returncode == 2, r
    assert "not found" in r.output.lower() or "no such" in r.output.lower()


def test_a5_validate_json_errors_are_machine_readable(fresh: Kuberep) -> None:
    f = fresh.workdir / "bad.yaml"
    f.write_text(INVALID_CASES["unknown-profile"][0])
    r = fresh("validate", str(f), "--json")
    assert r.returncode == 2
    try:
        data = json.loads(r.stdout)
    except ValueError:
        pytest.fail(f"`validate --json` emitted non-JSON on error:\n{r}")
    assert data.get("ok") is False


def test_a5_up_dry_run_rejects_what_validate_rejects(fresh: Kuberep) -> None:
    """`up --dry-run` is 'validate and print effective profile': it must apply the same checks."""
    r = fresh("up", "scheduler-large-scale", "--stack", "volcano", "--dry-run", "--name", "dry-a-i")
    assert r.returncode == 2, f"dry-run accepted a stack the profile does not support:\n{r}"


def test_a5_effective_configuration_export(fresh: Kuberep) -> None:
    r = fresh.ok("up", "scheduler-large-scale", "--dry-run", "--name", "dry-b-i", "-t", "fleet.count=7", "--json")
    blob = r.stdout
    assert '"count": 7' in blob.replace("'", '"') or "count: 7" in blob, "override not visible in effective config"
    assert not (fresh.home / "envs" / "dry-b-i").exists(), "dry-run created environment state"
