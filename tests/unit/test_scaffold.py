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


def kubebuilder(tmp: Path, kustomize: bool = True) -> None:
    """The parts of a `kubebuilder init` + `create api` tree that `kuberep init` looks at."""
    dep = deployment("controller-manager", "controller:latest", "system")
    patch = {"apiVersion": "apps/v1", "kind": "Deployment",  # a strategic-merge patch: no selector
             "metadata": {"name": "controller-manager", "namespace": "system"},
             "spec": {"template": {"spec": {"containers": [
                 {"name": "kube-rbac-proxy", "image": "gcr.io/kubebuilder/kube-rbac-proxy:v0.16.0"}]}}}}
    crd = {"apiVersion": "apiextensions.k8s.io/v1", "kind": "CustomResourceDefinition",
           "metadata": {"name": "widgets.demo.example.com"}, "spec": {}}
    write(tmp, "config/manager/manager.yaml",
          {"apiVersion": "v1", "kind": "Namespace", "metadata": {"name": "system"}}, dep)
    write(tmp, "config/default/manager_auth_proxy_patch.yaml", patch)
    write(tmp, "config/crd/bases/demo.example.com_widgets.yaml", crd)
    write(tmp, "config/rbac/role.yaml", {"apiVersion": "rbac.authorization.k8s.io/v1", "kind": "ClusterRole",
                                         "metadata": {"name": "manager-role"}, "rules": []})
    write(tmp, "config/samples/demo_v1_widget.yaml",
          {"apiVersion": "demo.example.com/v1", "kind": "Widget", "metadata": {"name": "widget-sample"}})
    if kustomize:
        write(tmp, "config/default/kustomization.yaml",
              {"namespace": "project-system", "namePrefix": "project-",
               "resources": ["../crd", "../rbac", "../manager"], "patches": [{"path": "manager_auth_proxy_patch.yaml"}]})
        write(tmp, "config/manager/kustomization.yaml",
              {"resources": ["manager.yaml"], "images": [{"name": "controller", "newName": "example.com/project"}]})
        write(tmp, "config/crd/kustomization.yaml", {"resources": ["bases/demo.example.com_widgets.yaml"]})
    (tmp / "Dockerfile").write_text("FROM scratch\n")


def test_kubebuilder_layout_uses_kustomize(tmp_path: Path) -> None:
    kubebuilder(tmp_path)
    spec = yaml.safe_load(scaffold(tmp_path))["spec"]
    assert spec["manifests"] == {"kustomize": "config/default"}
    assert spec["namespace"] == "project-system"
    assert spec["image"]["repository"] == "example.com/project"  # the manager, renamed; not kube-rbac-proxy
    assert spec["readiness"]["deployments"] == ["project-controller-manager"]
    assert spec["controller"] == {"deployment": "project-controller-manager"}


def test_kubebuilder_layout_without_kustomize_skips_samples_and_patches(tmp_path: Path) -> None:
    kubebuilder(tmp_path, kustomize=False)
    text = scaffold(tmp_path)  # also renders: the shipped Namespace matches spec.namespace and is dropped
    spec = yaml.safe_load(text)["spec"]
    assert spec["manifests"]["paths"] == ["config/crd/bases/demo.example.com_widgets.yaml",
                                          "config/manager/manager.yaml", "config/rbac/role.yaml"]
    assert spec["namespace"] == "system"
    assert spec["image"]["repository"] == "controller"
    assert spec["readiness"]["deployments"] == ["controller-manager"]


def test_deployments_once_and_image_only_from_a_full_deployment(tmp_path: Path) -> None:
    partial = {"apiVersion": "apps/v1", "kind": "Deployment", "metadata": {"name": "web"},
               "spec": {"template": {"spec": {"containers": [{"name": "proxy", "image": "example.local/proxy:1"}]}}}}
    write(tmp_path, "deploy/a-overlay.yaml", partial)
    write(tmp_path, "deploy/b-app.yaml", deployment("web", "example.local/web:dev"))
    write(tmp_path, "deploy/c-copy.yaml", deployment("web", "example.local/web:dev"))
    (tmp_path / "Dockerfile").write_text("FROM scratch\n")
    spec = yaml.safe_load(scaffold(tmp_path))["spec"]
    assert spec["readiness"]["deployments"] == ["web"]
    assert spec["image"]["repository"] == "example.local/web"


@pytest.mark.parametrize("kind", ["missing", "file"])
def test_bad_path_is_a_config_error(tmp_path: Path, kind: str) -> None:
    target = tmp_path / "nope"
    if kind == "file":
        target.write_text("x")
    with pytest.raises(ConfigError, match="missing" if kind == "missing" else "not a directory") as err:
        scaffold(target)
    assert err.value.hint


def test_init_cli_stdout_write_refuse_and_force(tmp_path: Path) -> None:
    from typer.testing import CliRunner

    from kuberep.cli import app

    write(tmp_path, "deploy/app.yaml", deployment("web", "example.local/web:dev", "shop"))
    target = tmp_path / "kuberep-component.yaml"
    res = CliRunner().invoke(app, ["init", str(tmp_path), "--stdout"])
    assert res.exit_code == 0 and "kind: DevComponent" in res.stdout and not target.exists()
    res = CliRunner().invoke(app, ["init", str(tmp_path)])
    assert res.exit_code == 0 and target.is_file()
    target.write_text("# edited by hand\n")
    res = CliRunner().invoke(app, ["init", str(tmp_path)])
    assert isinstance(res.exception, ConfigError) and "already exists" in str(res.exception)
    assert target.read_text() == "# edited by hand\n"
    res = CliRunner().invoke(app, ["init", str(tmp_path), "--force"])
    assert res.exit_code == 0 and "kind: DevComponent" in target.read_text()
