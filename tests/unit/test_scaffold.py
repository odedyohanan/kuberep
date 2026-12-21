"""`kuberep init`: a kuberep-component.yaml derived from a directory's manifests."""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest
import yaml

from kuberep.deploy import load_component
from kuberep.errors import ConfigError
from kuberep.scaffold import scaffold

EXAMPLE = Path(__file__).resolve().parents[2] / "examples" / "operator"


def deployment(name: str, image: str, namespace: str | None = None) -> dict:
    meta = {"name": name, **({"namespace": namespace} if namespace else {})}
    return {"apiVersion": "apps/v1", "kind": "Deployment", "metadata": meta,
            "spec": {"selector": {"matchLabels": {"app": name}}, "template": {
                "metadata": {"labels": {"app": name}}, "spec": {"containers": [{"name": "m", "image": image}]}}}}


def write(tmp: Path, rel: str, *docs: dict) -> None:
    (tmp / rel).parent.mkdir(parents=True, exist_ok=True)
    (tmp / rel).write_text(yaml.safe_dump_all(docs))


def test_example_operator_without_its_component_file(tmp_path: Path) -> None:
    for name in ("controller.py", "Dockerfile", "config"):
        src = EXAMPLE / name
        (shutil.copytree if src.is_dir() else shutil.copy2)(src, tmp_path / name)
    text = scaffold(tmp_path)
    (tmp_path / "kuberep-component.yaml").write_text(text)
    comp, _ = load_component(tmp_path)
    committed, _ = load_component(EXAMPLE)
    assert comp.spec.namespace == committed.spec.namespace == "greeting-system"  # from the RBAC binding
    assert comp.spec.image and comp.spec.image.repository == committed.spec.image.repository  # type: ignore[union-attr]
    assert comp.spec.crds == []  # CRDs in the manifests are found automatically
    assert set(comp.spec.manifests.paths) == {"config/crd.yaml", "config/deployment.yaml", "config/rbac.yaml"}
    assert comp.spec.readiness.deployments == ["greeting-operator"]
    assert comp.spec.controller.deployment == "greeting-operator"


def test_namespace_from_the_manifests_and_namespace_objects_left_out(tmp_path: Path) -> None:
    write(tmp_path, "deploy/app.yaml", deployment("web", "example.local/web:dev", "shop"))
    write(tmp_path, "deploy/ns.yaml", {"apiVersion": "v1", "kind": "Namespace", "metadata": {"name": "shop"}})
    data = yaml.safe_load(scaffold(tmp_path))
    assert data["spec"]["namespace"] == "shop"
    assert data["spec"]["manifests"]["paths"] == ["deploy/app.yaml"]
    assert "image" not in data["spec"]  # no Dockerfile: nothing to build


def test_fallback_namespace_and_name_option(tmp_path: Path) -> None:
    write(tmp_path, "app.yaml", deployment("web", "example.local/web:dev"))
    (tmp_path / "Dockerfile").write_text("FROM scratch\n")
    data = yaml.safe_load(scaffold(tmp_path, name="Shop Web"))
    assert data["metadata"]["name"] == "shop-web"
    assert data["spec"]["namespace"] == "shop-web-system"
    assert data["spec"]["image"]["repository"] == "example.local/web"


def test_no_manifests_is_actionable(tmp_path: Path) -> None:
    (tmp_path / "README.md").write_text("nothing here")
    with pytest.raises(ConfigError, match="no Kubernetes manifests"):
        scaffold(tmp_path)
