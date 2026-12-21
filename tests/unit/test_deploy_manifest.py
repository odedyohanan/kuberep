"""Unit tests for kuberep-component.yaml parsing and manifest rendering (no Docker, no cluster)."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from kuberep.deploy import COMPONENT_LABEL, DevComponent, load_component, render
from kuberep.errors import ConfigError
from kuberep.safety import OWNED_LABEL_KEY

EXAMPLE = Path(__file__).resolve().parents[2] / "examples" / "operator"


def write_component(tmp: Path, spec_overrides: dict | None = None, manifests: dict[str, str] | None = None) -> Path:
    manifests = manifests if manifests is not None else {
        "config/deploy.yaml": yaml.safe_dump({
            "apiVersion": "apps/v1", "kind": "Deployment", "metadata": {"name": "ctrl"},
            "spec": {"selector": {"matchLabels": {"app": "ctrl"}}, "template": {
                "metadata": {"labels": {"app": "ctrl"}},
                "spec": {"containers": [{"name": "m", "image": "example.local/ctrl:dev"},
                                        {"name": "side", "image": "busybox:1.36"}]}}}}),
    }
    for rel, text in manifests.items():
        (tmp / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp / rel).write_text(text)
    (tmp / "Dockerfile").write_text("FROM scratch\n")
    spec = {"namespace": "ctrl-system", "image": {"repository": "example.local/ctrl"},
            "manifests": {"paths": ["config"]}, "readiness": {"deployments": ["ctrl"]}}
    spec.update(spec_overrides or {})
    (tmp / "kuberep-component.yaml").write_text(yaml.safe_dump({
        "apiVersion": "kuberep.dev/v1alpha1", "kind": "DevComponent", "metadata": {"name": "ctrl"}, "spec": spec}))
    return tmp


def test_example_operator_manifest_parses_and_renders() -> None:
    comp, root = load_component(EXAMPLE)
    assert comp.metadata.name == "greeting-operator"
    assert comp.spec.crds == ["greetings.demo.kuberep.dev"]
    out = render(comp, root, "kuberep.local/greeting-operator:sha-abc")
    assert [d["kind"] for d in out["crds"]] == ["CustomResourceDefinition"]
    kinds = [d["kind"] for d in out["resources"]]
    assert {"ServiceAccount", "ClusterRole", "ClusterRoleBinding", "Deployment"} <= set(kinds)
    assert out["images"] == ["kuberep.local/greeting-operator:sha-abc"]
    assert len(out["sha256"]) == 64
    # the test definition referenced by the component exists and is valid
    from kuberep.scenarios.reconciliation import load_definition

    definition = load_definition(root / comp.spec.test.definition)
    assert definition.suite("default")[0].action == "create"


def test_render_substitutes_image_and_labels(tmp_path: Path) -> None:
    comp, root = load_component(write_component(tmp_path))
    out = render(comp, root, "example.local/ctrl:sha-123")
    dep = out["resources"][0]
    containers = dep["spec"]["template"]["spec"]["containers"]
    assert containers[0]["image"] == "example.local/ctrl:sha-123"
    assert containers[0]["imagePullPolicy"] == "IfNotPresent"
    assert containers[1]["image"] == "busybox:1.36"  # other images untouched
    assert dep["metadata"]["labels"][OWNED_LABEL_KEY] == "kuberep"
    assert dep["metadata"]["labels"][COMPONENT_LABEL] == "ctrl"
    assert out["substituted_containers"] == 1
    assert dep["spec"]["template"]["metadata"]["labels"] == {"app": "ctrl", COMPONENT_LABEL: "ctrl"}
    assert dep["spec"]["selector"] == {"matchLabels": {"app": "ctrl"}}


def test_render_checksum_is_deterministic_and_content_sensitive(tmp_path: Path) -> None:
    comp, root = load_component(write_component(tmp_path))
    a = render(comp, root, "example.local/ctrl:sha-1")["sha256"]
    assert a == render(comp, root, "example.local/ctrl:sha-1")["sha256"]
    assert a != render(comp, root, "example.local/ctrl:sha-2")["sha256"]


def test_missing_manifest_file_is_actionable(tmp_path: Path) -> None:
    with pytest.raises(ConfigError) as exc:
        load_component(tmp_path)
    assert "kuberep-component.yaml" in str(exc.value)
    assert exc.value.hint


def test_unknown_field_rejected(tmp_path: Path) -> None:
    write_component(tmp_path, {"imagez": {}})
    with pytest.raises(ConfigError, match="imagez"):
        load_component(tmp_path)


def test_paths_and_kustomize_are_exclusive(tmp_path: Path) -> None:
    write_component(tmp_path, {"manifests": {"paths": ["config"], "kustomize": "config"}})
    with pytest.raises(ConfigError, match="exactly one"):
        load_component(tmp_path)


def test_image_repository_must_not_have_tag() -> None:
    with pytest.raises(ValueError, match="tag or digest"):
        DevComponent.model_validate({"metadata": {"name": "x"}, "spec": {
            "namespace": "x", "image": {"repository": "example.local/x:dev"}, "manifests": {"paths": ["a"]}}})


def test_missing_manifest_path_rejected(tmp_path: Path) -> None:
    write_component(tmp_path, {"manifests": {"paths": ["nope"]}})
    with pytest.raises(ConfigError, match="'nope' does not exist"):
        load_component(tmp_path)


def test_namespace_mismatch_rejected(tmp_path: Path) -> None:
    text = yaml.safe_dump({"apiVersion": "v1", "kind": "ConfigMap", "metadata": {"name": "c", "namespace": "other"}})
    comp, root = load_component(write_component(tmp_path, {"image": None}, {"config/cm.yaml": text}))
    with pytest.raises(ConfigError, match="namespace 'other'"):
        render(comp, root)


def test_image_not_used_by_any_container_rejected(tmp_path: Path) -> None:
    text = yaml.safe_dump({"apiVersion": "v1", "kind": "ConfigMap", "metadata": {"name": "c"}})
    comp, root = load_component(write_component(tmp_path, None, {"config/cm.yaml": text}))
    with pytest.raises(ConfigError, match="no container"):
        render(comp, root, "example.local/ctrl:sha-1")


def test_invalid_names_rejected(tmp_path: Path) -> None:
    write_component(tmp_path, {"namespace": "Bad_NS"})
    with pytest.raises(ConfigError, match="DNS label"):
        load_component(tmp_path)


def test_namespace_objects_rejected_unless_spec_namespace(tmp_path: Path) -> None:
    def ns(name: str) -> str:
        return yaml.safe_dump({"apiVersion": "v1", "kind": "Namespace", "metadata": {"name": name}})

    comp, root = load_component(write_component(tmp_path / "other", {"image": None}, {"config/ns.yaml": ns("x")}))
    with pytest.raises(ConfigError, match="Namespace"):
        render(comp, root)
    cm = yaml.safe_dump({"apiVersion": "v1", "kind": "ConfigMap", "metadata": {"name": "c"}})
    comp, root = load_component(write_component(tmp_path / "own", {"image": None},
                                                {"config/ns.yaml": ns("ctrl-system"), "config/cm.yaml": cm}))
    assert [d["kind"] for d in render(comp, root)["resources"]] == ["ConfigMap"]  # KubeREP creates the namespace


def test_deploy_rejected_without_real_containers(tmp_path: Path) -> None:
    from types import SimpleNamespace

    from kuberep.config import Capability
    from kuberep.deploy import deploy
    from kuberep.errors import CapabilityError

    lab = SimpleNamespace(name="sim", backend_name="kwok", capabilities={Capability.CONTROL_PLANE,
                                                                        Capability.VIRTUAL_NODES})
    with pytest.raises(CapabilityError, match="no real container runtime"):
        deploy(lab, write_component(tmp_path))  # type: ignore[arg-type]


@pytest.mark.parametrize("entry", ["config/crd.yaml", "crd.yaml", "./config", "Greetings.Demo.Example"])
def test_crds_entries_must_be_crd_names(tmp_path: Path, entry: str) -> None:
    write_component(tmp_path, {"crds": [entry]})
    with pytest.raises(ConfigError, match="not a CRD name"):
        load_component(tmp_path)


def test_crds_entry_accepts_a_crd_name(tmp_path: Path) -> None:
    write_component(tmp_path, {"crds": ["greetings.demo.example.com"]})
    assert load_component(tmp_path)[0].spec.crds == ["greetings.demo.example.com"]
