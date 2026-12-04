"""Shared helpers for the black-box acceptance suite (spec section 32, scenarios A-J).

Rules this module enforces for every acceptance test:

* The product is only exercised through its public surfaces: the ``kuberep`` CLI (subprocess),
  the public Python API (``import kuberep`` in a subprocess), artifact files and Kubernetes API state
  read with ``kubectl --kubeconfig $(kuberep kubeconfig -e ENV)``. Nothing in ``src/kuberep`` is
  imported directly by the tests.
* Each test gets its own ``KUBEREP_HOME`` (tmp dir) and a FAKE ``KUBECONFIG`` so that a bug can
  never touch a real cluster.
* ``KUBEREP_EXTRA_CA_FILE`` is passed through from the caller's environment (never hard-coded).
* Environment names end in ``-i``; every environment a test creates is destroyed in a finalizer
  (``kuberep down -y``) even when the test fails, and the finalizer verifies no container is left.
* Feature gating is done by CLI introspection (``kuberep catalog list --json`` etc.), never by
  reading source code. Missing features skip with an explicit reason.
"""

from __future__ import annotations

import functools
import json
import os
import shutil
import subprocess
import sys
import tempfile
import uuid
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
ENV_SUFFIX = "-i"

# KUBEREP_HOME directories are created under a docker-visible base directory: the KWOK backend
# bind-mounts files from KUBEREP_HOME into containers, and on macOS VMs (Docker Desktop / colima)
# the default pytest tmp dir (/var/folders/...) is not shared with the VM - the mounts silently
# become empty directories (see defect list, round 1). Override with KUBEREP_ACCEPT_HOME_BASE.
HOME_BASE = Path(os.environ.get("KUBEREP_ACCEPT_HOME_BASE", str(REPO_ROOT / ".kuberep" / "acceptance")))


def shared_home(tag: str) -> Path:
    HOME_BASE.mkdir(parents=True, exist_ok=True)
    return Path(tempfile.mkdtemp(prefix=f"{tag[:20]}-", dir=HOME_BASE))


# Name substrings of docker containers that belong to other, unrelated clusters on the host and
# must survive every KubeREP operation (comma-separated, e.g. "kwok-other,kind-other").
FOREIGN_CLUSTER_MARKERS = tuple(m for m in os.environ.get("KUBEREP_ACCEPT_FOREIGN_CLUSTERS", "").split(",") if m)

FAKE_KUBECONFIG = {
    "apiVersion": "v1",
    "kind": "Config",
    "clusters": [
        {
            "name": "prod-remote",
            "cluster": {
                "server": "https://prod.k8s.invalid:6443",
                "insecure-skip-tls-verify": True,
            },
        }
    ],
    "users": [{"name": "prod-admin", "user": {"token": "not-a-real-token"}}],
    "contexts": [
        {"name": "prod-remote", "context": {"cluster": "prod-remote", "user": "prod-admin", "namespace": "default"}}
    ],
    "current-context": "prod-remote",
    "preferences": {},
}


# --------------------------------------------------------------------------------------------
# CLI runner
# --------------------------------------------------------------------------------------------


def kuberep_bin() -> str:
    """Locate the CLI under test: $KUBEREP_BIN, the repo venv, or PATH."""
    explicit = os.environ.get("KUBEREP_BIN")
    if explicit:
        return explicit
    venv = REPO_ROOT / ".venv" / "bin" / "kuberep"
    if venv.exists():
        return str(venv)
    found = shutil.which("kuberep")
    if not found:
        pytest.skip("kuberep CLI not installed (set KUBEREP_BIN or create .venv)")
    return found


def python_bin() -> str:
    """Python interpreter that has kuberep installed (next to the CLI)."""
    cand = Path(kuberep_bin()).parent / "python"
    return str(cand) if cand.exists() else sys.executable


def write_fake_kubeconfig(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump(FAKE_KUBECONFIG, sort_keys=False))
    return path


@dataclass
class Result:
    args: list[str]
    returncode: int
    stdout: str
    stderr: str

    @property
    def output(self) -> str:
        return self.stdout + self.stderr

    def json(self) -> Any:
        return json.loads(self.stdout)

    def __str__(self) -> str:  # nice pytest failure messages
        return (
            f"$ kuberep {' '.join(self.args)}\n"
            f"rc={self.returncode}\n--- stdout ---\n{self.stdout[-4000:]}\n--- stderr ---\n{self.stderr[-4000:]}"
        )


@dataclass
class Kuberep:
    """A KubeREP CLI bound to an isolated KUBEREP_HOME (and optionally an isolated HOME)."""

    home: Path  # KUBEREP_HOME
    workdir: Path
    kubeconfig: Path  # fake KUBECONFIG exported to every call
    user_home: Path | None = None  # when set, HOME is overridden too
    extra_env: dict[str, str] = field(default_factory=dict)
    created_envs: list[str] = field(default_factory=list)

    def __post_init__(self) -> None:
        # Relocate KUBEREP_HOME to a docker-visible directory (see HOME_BASE); keep the given name.
        self._own_home = shared_home(self.home.name) / "kuberep-home"
        self.home = self._own_home

    def environ(self) -> dict[str, str]:
        env = dict(os.environ)
        env["KUBEREP_HOME"] = str(self.home)
        env["KUBECONFIG"] = str(self.kubeconfig)
        env["COLUMNS"] = "200"
        env["NO_COLOR"] = "1"
        env.pop("KUBEREP_CATALOG_PATH", None)
        if self.user_home is not None:
            real_home = os.environ.get("HOME", "")
            env["HOME"] = str(self.user_home)
            # Keep the docker CLI talking to the same daemon/context even with a fake HOME.
            if "DOCKER_CONFIG" not in env and real_home and Path(real_home, ".docker").is_dir():
                env["DOCKER_CONFIG"] = str(Path(real_home, ".docker"))
        # KUBEREP_EXTRA_CA_FILE is inherited from the caller unchanged (if set).
        env.update(self.extra_env)
        return env

    def __call__(self, *args: str, timeout: float = 300, check: bool | None = None, input: str | None = None) -> Result:
        argv = [kuberep_bin(), *[str(a) for a in args]]
        try:
            p = subprocess.run(
                argv,
                cwd=self.workdir,
                env=self.environ(),
                capture_output=True,
                text=True,
                timeout=timeout,
                input=input,
            )
        except subprocess.TimeoutExpired as e:
            out = e.stdout.decode() if isinstance(e.stdout, bytes) else (e.stdout or "")
            err = e.stderr.decode() if isinstance(e.stderr, bytes) else (e.stderr or "")
            r = Result(list(map(str, args)), -9, out, err + f"\n[acceptance] TIMEOUT after {timeout}s")
            if check:
                raise AssertionError(str(r)) from None
            return r
        r = Result(list(map(str, args)), p.returncode, p.stdout, p.stderr)
        if check is True and r.returncode != 0:
            raise AssertionError(str(r))
        return r

    def ok(self, *args: str, timeout: float = 300) -> Result:
        return self(*args, timeout=timeout, check=True)

    def python(self, code: str, timeout: float = 600) -> Result:
        p = subprocess.run(
            [python_bin(), "-c", code],
            cwd=self.workdir,
            env=self.environ(),
            capture_output=True,
            text=True,
            timeout=timeout,
        )
        return Result(["<python>"], p.returncode, p.stdout, p.stderr)

    # -- environments -------------------------------------------------------------------------

    def up(self, profile: str, name: str, *extra: str, timeout: float = 900) -> Result:
        assert name.endswith(ENV_SUFFIX), f"acceptance env names must end in {ENV_SUFFIX}: {name}"
        self.created_envs.append(name)
        return self("up", profile, "--name", name, *extra, timeout=timeout)

    def env_kubeconfig(self, name: str) -> Path:
        r = self.ok("kubeconfig", "-e", name)
        path = Path(r.stdout.strip().splitlines()[-1].strip())
        assert path.is_file(), f"kuberep kubeconfig printed a non-existing path: {path}"
        return path

    def kubectl(self, name: str, *args: str, timeout: float = 120) -> subprocess.CompletedProcess[str]:
        """kubectl ALWAYS pinned to the env's isolated kubeconfig (never the default one)."""
        kc = self.env_kubeconfig(name)
        assert kc.resolve() != self.kubeconfig.resolve()
        env = self.environ()
        env["KUBECONFIG"] = str(kc)
        # The test's own kubectl must not write a discovery cache into (fake) ~/.kube, otherwise
        # HOME-untouched assertions would blame KubeREP for the test's side effects.
        env["KUBECACHEDIR"] = str(self.home.parent / "test-kubectl-cache")
        return subprocess.run(
            ["kubectl", "--kubeconfig", str(kc), *args],
            env=env,
            capture_output=True,
            text=True,
            timeout=timeout,
        )

    def kubectl_json(self, name: str, *args: str) -> Any:
        p = self.kubectl(name, *args, "-o", "json")
        assert p.returncode == 0, p.stderr
        return json.loads(p.stdout)

    def teardown(self) -> list[str]:
        """Destroy every env this runner created. Returns problems (does not raise)."""
        problems: list[str] = []
        for name in reversed(self.created_envs):
            r = self("down", "-y", "-e", name, timeout=600)
            if r.returncode != 0 and "no KubeREP environment" not in r.output:
                problems.append(f"down -e {name} failed: {r}")
            leftovers = docker_containers(f"kuberep-{name}")
            if leftovers:
                problems.append(f"containers left after down -e {name}: {leftovers}")
                self._last_resort_destroy(name)
                still = docker_containers(f"kuberep-{name}")
                if still:
                    problems.append(f"last-resort cleanup could not remove: {still}")
        self.created_envs.clear()
        if not problems:
            shutil.rmtree(self._own_home.parent, ignore_errors=True)
        return problems

    def _last_resort_destroy(self, name: str) -> None:
        """Test-infrastructure safety net used ONLY when `kuberep down` leaked a cluster.

        The leak is still reported as a test failure; this just keeps the shared docker host clean.
        Only clusters named ``kuberep-<name>`` with ``name`` ending in ``-i`` are touched, and the
        cluster tools are given a throw-away kubeconfig so no real kubeconfig is ever modified.
        """
        if not name.endswith(ENV_SUFFIX):
            return
        cluster = f"kuberep-{name}"
        scratch = Path(tempfile.mkdtemp(prefix="kuberep-accept-cleanup-"))
        kc = scratch / "kubeconfig"
        kc.write_text("")
        env = self.environ()
        env["KUBECONFIG"] = str(kc)
        kwok_workdir = self.home / "envs" / name / "kwok"
        if shutil.which("kwokctl"):
            kenv = dict(env, KWOK_WORKDIR=str(kwok_workdir)) if kwok_workdir.is_dir() else env
            subprocess.run(
                ["kwokctl", "--name", cluster, "delete", "cluster", "--kubeconfig", str(kc)],
                env=kenv,
                capture_output=True,
                timeout=300,
            )
        if shutil.which("kind"):
            subprocess.run(
                ["kind", "delete", "cluster", "--name", cluster, "--kubeconfig", str(kc)],
                env=env,
                capture_output=True,
                timeout=300,
            )
        shutil.rmtree(scratch, ignore_errors=True)


# --------------------------------------------------------------------------------------------
# Host helpers
# --------------------------------------------------------------------------------------------


@functools.cache
def docker_available() -> bool:
    if not shutil.which("docker"):
        return False
    try:
        return subprocess.run(["docker", "info"], capture_output=True, timeout=30).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def docker_containers(substring: str) -> list[str]:
    if not docker_available():
        return []
    p = subprocess.run(["docker", "ps", "-a", "--format", "{{.Names}}"], capture_output=True, text=True, timeout=60)
    return [n for n in p.stdout.split() if substring in n]


def unique_env(prefix: str) -> str:
    """Short, unique env name ending in -i (names are limited to 32 chars)."""
    return f"{prefix[:18]}-{uuid.uuid4().hex[:5]}{ENV_SUFFIX}"


def file_digest(path: Path) -> bytes:
    return path.read_bytes()


# --------------------------------------------------------------------------------------------
# Feature introspection (public CLI only, cached per session)
# --------------------------------------------------------------------------------------------


@functools.cache
def _introspection_runner() -> Kuberep:
    d = Path(tempfile.mkdtemp(prefix="kuberep-accept-introspect-"))
    return Kuberep(home=d / "home", workdir=d, kubeconfig=write_fake_kubeconfig(d / "kubeconfig"))


@functools.cache
def catalog_names(kind: str = "profiles") -> frozenset[str]:
    r = _introspection_runner()("catalog", "list", kind, "--json", timeout=120)
    if r.returncode != 0:
        return frozenset()
    try:
        return frozenset(e["name"] for e in json.loads(r.stdout))
    except (ValueError, KeyError, TypeError):
        return frozenset()


@functools.cache
def catalog_entry(name: str, kind: str = "profile") -> dict[str, Any] | None:
    r = _introspection_runner()("catalog", "show", name, "--kind", kind, "--json", timeout=120)
    if r.returncode != 0:
        return None
    try:
        return json.loads(r.stdout)
    except ValueError:
        return None


@functools.cache
def cli_commands(*group: str) -> frozenset[str]:
    """Command names listed in ``kuberep [group] --help``."""
    r = _introspection_runner()(*group, "--help", timeout=60)
    names: set[str] = set()
    in_commands = False
    for line in r.stdout.splitlines():
        s = line.strip("│ \t")
        if "Commands" in line and ("─" in line or line.strip().startswith("Commands")):
            in_commands = True
            continue
        if in_commands and s and not s.startswith("─") and not s.startswith("╰"):
            first = s.split()[0]
            if first.replace("-", "").isalnum() and line.lstrip("│").startswith(" " + first):
                names.add(first)
    return frozenset(names)


def has_profile(name: str) -> bool:
    return name in catalog_names("profiles")


def has_stack(name: str) -> bool:
    return name in catalog_names("stacks")


def has_scenario(name: str) -> bool:
    return name in catalog_names("scenarios")


def has_command(*path: str) -> bool:
    return path[-1] in cli_commands(*path[:-1])


def requires_profile(*names: str) -> pytest.MarkDecorator:
    missing = [n for n in names if not has_profile(n)]
    return pytest.mark.skipif(bool(missing), reason=f"profile(s) not in `kuberep catalog list`: {missing}")


def requires_stack(*names: str) -> pytest.MarkDecorator:
    missing = [n for n in names if not has_stack(n)]
    return pytest.mark.skipif(bool(missing), reason=f"stack(s) not in `kuberep catalog list stacks`: {missing}")


def requires_scenario(*names: str) -> pytest.MarkDecorator:
    missing = [n for n in names if not has_scenario(n)]
    return pytest.mark.skipif(bool(missing), reason=f"scenario(s) not in `kuberep catalog list scenarios`: {missing}")


def requires_command(*path: str) -> pytest.MarkDecorator:
    return pytest.mark.skipif(not has_command(*path), reason=f"`kuberep {' '.join(path)}` not in --help")


needs_docker = pytest.mark.skipif(not docker_available(), reason="docker daemon not available")


# --------------------------------------------------------------------------------------------
# Experiment YAML helpers
# --------------------------------------------------------------------------------------------


def experiment_yaml(
    *,
    name: str,
    profile: str,
    scenario: str,
    env_name: str | None = None,
    stack: str | None = None,
    parameters: dict[str, Any] | None = None,
    seed: int | None = 42,
    topology_parameters: dict[str, Any] | None = None,
    extra: dict[str, Any] | None = None,
    results: str = "./results",
) -> dict[str, Any]:
    doc: dict[str, Any] = {
        "apiVersion": "kuberep.dev/v1alpha1",
        "kind": "Experiment",
        "metadata": {"name": name},
        "environment": {"profile": profile},
        "workload": {"source": "synthetic", "scenario": scenario, "parameters": parameters or {}},
        "artifacts": {"directory": results},
    }
    if env_name:
        doc["environment"]["name"] = env_name
    if seed is not None:
        doc["workload"]["seed"] = seed
    if stack:
        doc["scheduling"] = {"stack": stack}
    if topology_parameters:
        doc["topology"] = {"parameters": topology_parameters}
    for k, v in (extra or {}).items():
        doc[k] = v
    return doc


def write_yaml(path: Path, doc: Any) -> Path:
    path.write_text(doc if isinstance(doc, str) else yaml.safe_dump(doc, sort_keys=False))
    return path


# --------------------------------------------------------------------------------------------
# Artifact assertions (spec section 28 + 27 "critical metric correctness")
# --------------------------------------------------------------------------------------------

PROVENANCES = {"measured", "derived", "simulated", "estimated", "unavailable"}


def result_dirs(base: Path) -> list[Path]:
    """Experiment result directories under an artifact base dir (newest last)."""
    if not base.is_dir():
        return []
    dirs = [p for p in base.rglob("*") if p.is_dir() and (p / "summary.json").is_file()]
    return sorted(dirs, key=lambda p: p.stat().st_mtime)


def load_metrics(rdir: Path) -> list[dict[str, Any]]:
    data = json.loads((rdir / "metrics.json").read_text())
    if isinstance(data, dict):
        data = data.get("metrics", data)
    if isinstance(data, dict):  # {name: {...}}
        data = [dict(v, name=k) if isinstance(v, dict) else {"name": k, "value": v} for k, v in data.items()]
    assert isinstance(data, list), f"metrics.json has unexpected shape: {type(data)}"
    return data


def assert_result_artifacts(rdir: Path, *, virtual: bool) -> dict[str, Any]:
    """Section 28: machine-readable summary + metrics with provenance, recorded inputs, events.

    When ``virtual`` (KWOK nodes), additionally enforce section 27: no metric may claim measured
    CPU/GPU *utilization* and completions must be labelled simulated.
    """
    assert rdir.is_dir(), rdir
    summary = json.loads((rdir / "summary.json").read_text())
    assert isinstance(summary, dict)
    # recorded inputs / effective configuration
    assert any((rdir / n).is_file() for n in ("effective-config.yaml", "manifest.yaml", "manifest.json")), sorted(
        p.name for p in rdir.iterdir()
    )
    # workload inputs + raw observations
    assert (rdir / "workload.jsonl").is_file(), "workload inputs (workload.jsonl) not recorded"
    assert (rdir / "workload.jsonl").read_text().strip(), "workload.jsonl is empty"
    assert (rdir / "events.jsonl").is_file(), "raw Kubernetes events (events.jsonl) not recorded"
    # provenance / versions
    assert any((rdir / n).is_file() for n in ("environment.json", "dependency-versions.json")), (
        "no environment / dependency version provenance recorded"
    )
    metrics = load_metrics(rdir)
    assert metrics, "metrics.json has no metrics"
    for m in metrics:
        prov = m.get("provenance")
        assert prov in PROVENANCES, f"metric without valid provenance: {m}"
        assert m.get("source") or prov == "unavailable", f"metric without source: {m}"
        if prov == "unavailable":
            assert m.get("value") in (None, "", [], {}), f"'unavailable' metric carries a value: {m}"
    if virtual:
        for m in metrics:
            name = str(m.get("name", "")).lower()
            if "utilization" in name or "utilisation" in name:
                assert m.get("provenance") != "measured", f"virtual-node utilization reported as measured: {m}"
            if any(k in name for k in ("cpu_usage", "gpu_usage", "gpu_util", "cpu_util")):
                assert m.get("provenance") != "measured", f"virtual-node usage reported as measured: {m}"
            if "complet" in name or "makespan" in name or "duration" in name:
                assert m.get("provenance") in {"simulated", "unavailable", "derived", "estimated"}, (
                    f"completion-derived metric on virtual nodes not labelled simulated: {m}"
                )
                if m.get("provenance") == "derived":
                    blob = json.dumps(m).lower()
                    assert "simulat" in blob, f"completion metric on KWOK derived without simulation note: {m}"
    return summary


# --------------------------------------------------------------------------------------------
# Fixtures
# --------------------------------------------------------------------------------------------


@pytest.fixture
def kuberep(tmp_path: Path, request: pytest.FixtureRequest) -> Iterator[Kuberep]:
    """Isolated CLI; every env created through ``kuberep.up`` is destroyed afterwards."""
    work = tmp_path / "work"
    work.mkdir()
    k = Kuberep(
        home=tmp_path / "kuberep-home", workdir=work, kubeconfig=write_fake_kubeconfig(tmp_path / "fake-kubeconfig")
    )
    yield k
    problems = k.teardown()
    # A leaked cluster is a defect in its own right: fail loudly (but only after cleanup was tried).
    if problems:
        pytest.fail("teardown problems:\n" + "\n".join(problems))


@pytest.fixture
def fresh_env_name(request: pytest.FixtureRequest) -> str:
    return unique_env(request.node.name.replace("test_", "").replace("_", "-").lower())


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    for item in items:
        if "tests/acceptance" in str(item.fspath).replace(os.sep, "/"):
            item.add_marker(pytest.mark.acceptance)
