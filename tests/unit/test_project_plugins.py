"""Project plugins: Python files a profile lists in ``spec.plugins``, imported only when it is used."""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
import yaml

from kuberep import plugins as plugins_mod
from kuberep.catalog import Catalog
from kuberep.errors import ConfigError
from kuberep.observe.collectors import COLLECTORS

BASE = "scheduler-large-scale"

PLUGIN = '''
from kuberep.observe.collectors import Collector, register_collector

@register_collector
class ProjectCollector(Collector):
    NAME = "{name}"
'''


@pytest.fixture
def project(isolated_home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    monkeypatch.delenv("KUBEREP_CATALOG_PATH", raising=False)
    proj = tmp_path / "repo" / ".kuberep"
    (proj / "profiles").mkdir(parents=True)
    (proj / "plugins").mkdir()
    monkeypatch.setenv("KUBEREP_PROJECT_DIR", str(proj))
    before = set(COLLECTORS)
    yield proj
    for name in set(COLLECTORS) - before:
        COLLECTORS.pop(name)


def _collector_plugin(proj: Path, file: str = "proj_collector.py") -> str:
    name = f"proj-{uuid.uuid4().hex[:8]}"
    (proj / "plugins" / file).write_text(PLUGIN.format(name=name))
    return name


def _save_as_created(lab: Any) -> None:
    """Persist the state as `up` would (effective profile recorded), without a cluster."""
    lab.state.effective_profile = {**lab.profile.spec.model_dump(mode="json", exclude={"topology"}),
                                   "topology": lab.topology.model_dump(mode="json")}
    lab.state.save()


def _profile(proj: Path, name: str, spec: dict[str, Any]) -> None:
    doc = {"apiVersion": "kuberep.dev/v1alpha1", "kind": "Profile", "metadata": {"name": name}, "spec": spec}
    (proj / "profiles" / f"{name}.yaml").write_text(yaml.safe_dump(doc))


def test_discovery_does_not_import(project: Path) -> None:
    col = _collector_plugin(project)
    _profile(project, "mine", {"extends": BASE, "plugins": ["proj_collector.py"], "add_collectors": [col]})
    cat = Catalog.load()
    assert cat.plugin_files["mine"] == [(project / "plugins" / "proj_collector.py").resolve()]
    assert col not in COLLECTORS


def test_lab_imports_plugins_and_records_them(project: Path) -> None:
    from kuberep.lab import Lab

    col = _collector_plugin(project)
    _profile(project, "mine", {"extends": BASE, "plugins": ["proj_collector.py"], "add_collectors": [col]})
    lab = Lab("mine", name="plug")
    assert col in COLLECTORS
    assert lab.state.plugin_files == [str((project / "plugins" / "proj_collector.py").resolve())]


def test_attach_reimports_from_state(project: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from kuberep.lab import Lab

    col = _collector_plugin(project)
    _profile(project, "mine", {"extends": BASE, "plugins": ["proj_collector.py"], "add_collectors": [col]})
    _save_as_created(Lab("mine", name="plug"))
    COLLECTORS.pop(col)
    monkeypatch.setattr(plugins_mod, "_loaded", {})
    monkeypatch.setenv("KUBEREP_PROJECT_DIR", "none")  # attach must not depend on the catalog
    Lab.attach("plug")
    assert col in COLLECTORS


def test_attach_survives_missing_plugin(project: Path) -> None:
    from kuberep.lab import Lab

    _collector_plugin(project)
    _profile(project, "mine", {"extends": BASE, "plugins": ["proj_collector.py"]})
    _save_as_created(Lab("mine", name="plug"))
    (project / "plugins" / "proj_collector.py").unlink()
    plugins_mod._loaded.clear()
    assert Lab.attach("plug").name == "plug"


def test_validate_all_loads_plugins(project: Path) -> None:
    col = _collector_plugin(project)
    _profile(project, "mine", {"extends": BASE, "plugins": ["proj_collector.py"], "add_collectors": [col]})
    problems = [p for p in Catalog.load().validate_all() if "profile mine" in p]
    assert problems == []


def test_child_inherits_parent_plugins(project: Path) -> None:
    _collector_plugin(project, "a.py")
    _collector_plugin(project, "b.py")
    _profile(project, "parent", {"extends": BASE, "plugins": ["a.py"]})
    _profile(project, "child", {"extends": "parent", "plugins": ["b.py"]})
    cat = Catalog.load()
    assert [f.name for f in cat.plugin_files["child"]] == ["a.py", "b.py"]
    assert cat.profile("child").spec.plugins == ["a.py", "b.py"]


def test_full_profile_plugins_relative_to_its_dir(project: Path) -> None:
    _collector_plugin(project)
    full = Catalog.load().profile(BASE).model_dump(mode="json")
    full["metadata"]["name"] = "full"
    full["spec"]["plugins"] = ["proj_collector.py"]
    (project / "profiles" / "full.yaml").write_text(yaml.safe_dump(full))
    assert Catalog.load().plugin_files["full"] == [(project / "plugins" / "proj_collector.py").resolve()]


@pytest.mark.parametrize("bad", ["../evil.py", "sub/x.py", "x.txt", "/abs/x.py", "-x.py"])
def test_bad_plugin_names_rejected(project: Path, bad: str) -> None:
    _profile(project, "mine", {"extends": BASE, "plugins": [bad]})
    with pytest.raises(ConfigError, match="file name"):
        Catalog.load()


def test_missing_plugin_file_rejected(project: Path) -> None:
    _profile(project, "mine", {"extends": BASE, "plugins": ["absent.py"]})
    with pytest.raises(ConfigError, match="not found"):
        Catalog.load()


def test_failing_plugin_reports_its_name(project: Path) -> None:
    (project / "plugins" / "broken.py").write_text("raise RuntimeError('boom')\n")
    _profile(project, "mine", {"extends": BASE, "plugins": ["broken.py"]})
    cat = Catalog.load()
    with pytest.raises(ConfigError, match="broken.py failed to import: RuntimeError: boom"):
        cat.load_profile_plugins("mine")
    assert any("broken.py" in p for p in cat.validate_all())


def test_plugins_cannot_be_overridden(project: Path) -> None:
    from kuberep.lab import Lab

    with pytest.raises(ConfigError, match="plugins cannot be overridden"):
        Lab(BASE, name="x", overrides={"spec": {"plugins": ["anything.py"]}})


def test_same_file_imported_once(project: Path) -> None:
    (project / "plugins" / "counter.py").write_text(
        "import builtins\nbuiltins._kuberep_count = getattr(builtins, '_kuberep_count', 0) + 1\n")
    import builtins

    plugins_mod.load_plugin_files([project / "plugins" / "counter.py"])
    plugins_mod.load_plugin_files([project / "plugins" / "counter.py"])
    assert builtins._kuberep_count == 1  # type: ignore[attr-defined]
    del builtins._kuberep_count  # type: ignore[attr-defined]
