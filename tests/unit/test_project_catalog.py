"""Project catalog discovery: a ``.kuberep/`` folder in the user's project extends the catalog."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
import yaml
from typer.testing import CliRunner

from kuberep.catalog import BUILTIN, Catalog, find_project_dir
from kuberep.errors import ConfigError


@pytest.fixture
def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """HOME and KUBEREP_HOME inside tmp; a git repo at tmp/repo with a nested working directory."""
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("KUBEREP_HOME", str(home / ".kuberep"))
    monkeypatch.delenv("KUBEREP_PROJECT_DIR", raising=False)
    monkeypatch.delenv("KUBEREP_CATALOG_PATH", raising=False)
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    (repo / "src" / "pkg").mkdir(parents=True)
    monkeypatch.chdir(repo / "src" / "pkg")
    return repo


def _write_topology(catdir: Path, name: str, description: str = "project topology") -> None:
    doc = yaml.safe_load((BUILTIN / "topologies" / "dev.yaml").read_text().split("\n---")[0])
    doc["metadata"]["name"] = name
    doc["metadata"]["description"] = description
    (catdir / "topologies").mkdir(parents=True, exist_ok=True)
    (catdir / "topologies" / f"{name}.yaml").write_text(yaml.safe_dump(doc))


def _builtin_topology_name() -> str:
    doc = yaml.safe_load((BUILTIN / "topologies" / "dev.yaml").read_text().split("\n---")[0])
    return doc["metadata"]["name"]


def test_found_from_nested_working_directory(env: Path) -> None:
    (env / ".kuberep").mkdir()
    assert find_project_dir() == (env / ".kuberep").resolve()


def test_nearest_folder_wins(env: Path) -> None:
    (env / ".kuberep").mkdir()
    (env / "src" / ".kuberep").mkdir()
    assert find_project_dir() == (env / "src" / ".kuberep").resolve()


def test_search_stops_at_repository_root(env: Path, tmp_path: Path) -> None:
    (tmp_path / ".kuberep").mkdir()  # above the repo root: not this project's
    assert find_project_dir() is None


def test_home_and_state_dir_never_used(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    home = tmp_path / "home"
    (home / ".kuberep").mkdir(parents=True)  # KubeREP's state dir, not a project folder
    (home / "work").mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("KUBEREP_HOME", str(home / ".kuberep"))
    monkeypatch.delenv("KUBEREP_PROJECT_DIR", raising=False)
    monkeypatch.chdir(home / "work")
    assert find_project_dir() is None
    monkeypatch.chdir(home)
    assert find_project_dir() is None


def test_custom_state_dir_inside_project_is_skipped(env: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("KUBEREP_HOME", str(env / ".kuberep"))
    (env / ".kuberep").mkdir()
    assert find_project_dir() is None


def test_env_override_and_disable(env: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (env / ".kuberep").mkdir()
    other = tmp_path / "elsewhere"
    other.mkdir()
    monkeypatch.setenv("KUBEREP_PROJECT_DIR", str(other))
    assert find_project_dir() == other
    monkeypatch.setenv("KUBEREP_PROJECT_DIR", "none")
    assert find_project_dir() is None
    monkeypatch.setenv("KUBEREP_PROJECT_DIR", str(tmp_path / "missing"))
    with pytest.raises(ConfigError):
        find_project_dir()


def test_project_entries_load_and_override(env: Path) -> None:
    builtin = _builtin_topology_name()
    _write_topology(env / ".kuberep", "my-topology")
    _write_topology(env / ".kuberep", builtin, description="overridden by project")
    cat = Catalog.load()
    assert cat.project_dir == (env / ".kuberep").resolve()
    assert "my-topology" in cat.topologies
    assert cat.origins["Topology/my-topology"] == "project"
    assert cat.topologies[builtin].metadata.description == "overridden by project"
    assert cat.origins[f"Topology/{builtin}"] == "project"


def test_order_path_then_project_then_extra(env: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path_dir, extra_dir = tmp_path / "pathcat", tmp_path / "extracat"
    _write_topology(path_dir, "shared", description="from path")
    _write_topology(env / ".kuberep", "shared", description="from project")
    monkeypatch.setenv("KUBEREP_CATALOG_PATH", str(path_dir))
    cat = Catalog.load()
    assert cat.topologies["shared"].metadata.description == "from project"
    _write_topology(extra_dir, "shared", description="from extra")
    cat = Catalog.load(extra_dirs=[extra_dir])
    assert cat.topologies["shared"].metadata.description == "from extra"
    assert cat.origins["Topology/shared"] == "extra"


def test_project_false_skips_discovery(env: Path) -> None:
    _write_topology(env / ".kuberep", "my-topology")
    cat = Catalog.load(project=False)
    assert "my-topology" not in cat.topologies
    assert cat.project_dir is None


def test_builtin_origins(env: Path) -> None:
    cat = Catalog.load()
    assert cat.project_dir is None
    assert set(cat.origins.values()) == {"builtin"}


def test_invalid_project_entry_fails_loudly(env: Path) -> None:
    (env / ".kuberep" / "topologies").mkdir(parents=True)
    (env / ".kuberep" / "topologies" / "bad.yaml").write_text("apiVersion: kuberep.dev/v1alpha1\nkind: Profile\n")
    with pytest.raises(ConfigError):
        Catalog.load()


def test_catalog_cli_shows_origin(env: Path) -> None:
    from kuberep.cli import app

    _write_topology(env / ".kuberep", "my-topology")
    runner = CliRunner()
    res = runner.invoke(app, ["catalog", "list", "topologies", "--json"])
    assert res.exit_code == 0, res.output
    rows = {r["name"]: r for r in json.loads(res.output)}
    assert rows["my-topology"]["origin"] == "project"
    assert rows[_builtin_topology_name()]["origin"] == "builtin"
    res = runner.invoke(app, ["catalog", "list", "topologies"])
    assert "project" in res.output


def test_catalog_show_hints_the_right_kind(env: Path) -> None:
    from kuberep.cli import app

    res = CliRunner().invoke(app, ["catalog", "show", "homogeneous-batch"])
    assert res.exit_code != 0
    assert "add --kind scenario" in str(res.exception.hint)  # type: ignore[union-attr]
