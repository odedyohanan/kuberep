"""State transitions, ownership and re-attach rules of Lab, without creating clusters."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from kuberep import Lab
from kuberep.errors import ConfigError, EnvironmentNotFound, SafetyError
from kuberep.state import EnvState, envs_dir, resolve_env, set_current, validate_env_name


def test_env_name_validation() -> None:
    assert validate_env_name("sls-c") == "sls-c"
    for bad in ("Bad", "-x", "x-", "a" * 40, "a_b", ""):
        with pytest.raises(ConfigError):
            validate_env_name(bad)


def test_state_roundtrip_and_tolerant_loading(isolated_home: Path) -> None:
    st = EnvState(name="e1", profile="p", backend="kwok", cluster_name="kuberep-e1", kubeconfig="kc")
    st.save()
    loaded = EnvState.load("e1")
    assert loaded.uid == st.uid and loaded.persistent is True
    data = json.loads((envs_dir() / "e1" / "state.json").read_text())
    data["field_from_the_future"] = 1
    for k in ("uid", "component_owners", "persistent"):
        data.pop(k)  # state written by an older version
    (envs_dir() / "e1" / "state.json").write_text(json.dumps(data))
    old = EnvState.load("e1")
    assert old.component_owners == {} and old.uid
    with pytest.raises(EnvironmentNotFound):
        EnvState.load("nope")


def test_resolve_env(isolated_home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    with pytest.raises(EnvironmentNotFound):
        resolve_env(None)
    EnvState(name="a", profile="p", backend="kwok", cluster_name="kuberep-a", kubeconfig="k").save()
    assert resolve_env(None).name == "a"  # the single env
    EnvState(name="b", profile="p", backend="kwok", cluster_name="kuberep-b", kubeconfig="k").save()
    set_current("b")
    assert resolve_env(None).name == "b"  # current marker when ambiguous
    monkeypatch.setenv("KUBEREP_ENV", "a")
    assert resolve_env(None).name == "a"
    assert resolve_env("b").name == "b"


def test_lab_construction_has_no_side_effects(isolated_home: Path) -> None:
    lab = Lab("infra-kwok-small", name="side")
    assert not (envs_dir() / "side").exists()
    assert lab.state.status == "creating" and not lab.created
    kc = isolated_home / "user-kc"
    kc.write_text(local_kubeconfig(extra_remote=True))
    Lab("infra-kind-single", name="ex", kubeconfig=kc, context="local", allow_existing=True)
    assert not (envs_dir() / "ex").exists()


def test_lab_refuses_to_adopt_an_existing_env_name(isolated_home: Path) -> None:
    EnvState(name="taken", profile="infra-kwok-small", backend="kwok", cluster_name="kuberep-taken",
             kubeconfig="k", status="ready").save()
    with pytest.raises(ConfigError, match="already exists"):
        Lab("infra-kwok-small", name="taken")
    # a failed/destroyed leftover state may be reused
    EnvState(name="gone", profile="infra-kwok-small", backend="kwok", cluster_name="kuberep-gone",
             kubeconfig="k", status="destroyed").save()
    Lab("infra-kwok-small", name="gone")


def test_up_refuses_to_adopt_a_foreign_cluster(isolated_home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    lab = Lab("infra-kwok-small", name="adopt")
    monkeypatch.setattr(type(lab.backend), "check_prerequisites", classmethod(lambda cls: None))
    monkeypatch.setattr(lab.backend, "exists", lambda: True)
    destroyed = []
    monkeypatch.setattr(lab.backend, "destroy", lambda: destroyed.append(1))
    with pytest.raises(SafetyError, match="not recorded"):
        lab.up()
    assert not destroyed and not EnvState.exists("adopt")


def test_failed_up_destroys_only_what_it_created(isolated_home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    lab = Lab("infra-kwok-small", name="fail")
    b = lab.backend
    monkeypatch.setattr(type(b), "check_prerequisites", classmethod(lambda cls: None))
    monkeypatch.setattr(b, "exists", lambda: False)
    monkeypatch.setattr(lab, "preflight", lambda: {"result": "ok"})
    destroyed = []

    def boom() -> None:
        raise RuntimeError("create failed half-way")

    monkeypatch.setattr(b, "create", boom)
    monkeypatch.setattr(b, "destroy", lambda: destroyed.append(1))
    monkeypatch.setattr(b, "diagnostics", lambda out: [])
    with pytest.raises(RuntimeError):
        lab.up()
    assert destroyed == [1]
    assert EnvState.load("fail").status == "destroyed"


def test_exit_only_downs_what_this_lab_created(isolated_home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    lab = Lab("infra-kwok-small", name="ephem")
    monkeypatch.setattr(lab, "down", lambda: pytest.fail("must not down an env it did not create"))
    lab.__exit__(None, None, None)
    lab._created = True
    calls = []
    monkeypatch.setattr(lab, "down", lambda: calls.append(1))
    lab.__exit__(None, None, None)
    assert calls == [1]
    lab.persistent = True
    lab.__exit__(None, None, None)
    assert calls == [1]


def _write_env(name: str, profile: str, backend: str, eff: dict, **kw) -> None:
    EnvState(name=name, profile=profile, backend=backend,
             cluster_name=kw.pop("cluster_name", f"kuberep-{name}"),
             kubeconfig=str(envs_dir() / name / "kubeconfig"), status="ready", effective_profile=eff, **kw).save()


def test_attach_works_from_state_alone(isolated_home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    eff = {"backend": "kwok", "supported_stacks": ["default"], "scheduling_stack": "default",
           "topology": {"pools": [{"name": "zz", "kind": "virtual", "count": 7}]}}
    _write_env("orph", "profile-not-in-any-catalog", "kwok", eff, kubernetes_version="v1.35.5")
    monkeypatch.delenv("KUBEREP_CATALOG_PATH")
    lab = Lab.attach("orph")
    assert lab.backend_name == "kwok" and lab.topology.total() == 7
    assert lab.kubernetes_version == "v1.35.5" and lab.backend.effective_kubernetes_version() == "v1.35.5"
    assert lab.profile.metadata.name == "profile-not-in-any-catalog"
    assert lab.persistent and not lab.created


def test_attach_existing_env(isolated_home: Path) -> None:
    eff = {"backend": "kind", "topology": {"pools": []}}
    _write_env("ex2", "infra-kind-single", "existing", eff, cluster_name="existing-ex2")
    lab = Lab.attach("ex2")
    assert lab.backend_name == "existing"
    with pytest.raises(ConfigError, match="not possible for an existing cluster"):
        lab._recreate()


def test_recreate_refused_with_deployed_components(isolated_home: Path) -> None:
    eff = {"backend": "kwok", "topology": {"pools": []}}
    _write_env("dep", "infra-kwok-small", "kwok", eff, deployed=[{"name": "my-operator"}])
    with pytest.raises(ConfigError, match="my-operator"):
        Lab.attach("dep")._recreate()


def test_existing_requires_opt_in_and_context(isolated_home: Path) -> None:
    kc = isolated_home / "user-kc"
    kc.write_text(local_kubeconfig())
    with pytest.raises(SafetyError, match="allow_existing"):
        Lab("infra-kind-single", name="e", kubeconfig=kc, context="local")
    with pytest.raises(ConfigError, match="context"):
        Lab("infra-kind-single", name="e", kubeconfig=kc, allow_existing=True)
    lab = Lab("infra-kind-single", name="e", kubeconfig=kc, context="local", allow_existing=True)
    assert lab.backend_name == "existing" and lab.topology.pools == []
    assert lab.state.cluster_name == "existing-e"


@pytest.mark.skipif(shutil.which("kubectl") is None, reason="kubectl not installed")
def test_existing_registration_stores_only_the_selected_context(isolated_home: Path) -> None:
    import yaml

    kc = isolated_home / "user-kc"
    kc.write_text(local_kubeconfig(extra_remote=True))
    lab = Lab("infra-kind-single", name="reg", kubeconfig=kc, context="local", allow_existing=True)
    lab.backend.register(kc, "local")
    stored = yaml.safe_load(Path(lab.state.kubeconfig).read_text())
    assert [c["name"] for c in stored["contexts"]] == ["local"]
    assert [c["name"] for c in stored["clusters"]] == ["local"]
    assert "prod" not in Path(lab.state.kubeconfig).read_text()


def test_component_install_on_existing_needs_consent(isolated_home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from kuberep import components as comp_mod

    eff = {"backend": "kind", "topology": {"pools": []}}
    _write_env("ex3", "infra-kind-single", "existing", eff, cluster_name="existing-ex3")
    lab = Lab.attach("ex3")
    lab._kube = object()  # type: ignore[assignment]
    monkeypatch.setattr(comp_mod, "detect_present", lambda kube, comp: [])
    with pytest.raises(SafetyError, match="allow-component-install"):
        lab.install_component("infra-never-ready")
    monkeypatch.setattr(comp_mod, "detect_present", lambda kube, comp: ["helm release x"])
    from kuberep.errors import ComponentError

    with pytest.raises(ComponentError, match="not installed by KubeREP"):
        lab.install_component("infra-never-ready")
    lab.state.components.append("infra-never-ready")
    lab.state.component_owners["infra-never-ready"] = "preexisting"
    with pytest.raises(SafetyError, match="refusing to remove"):
        lab.remove_component("infra-never-ready")


from infra_fixtures import isolated_home, local_kubeconfig  # noqa: E402,F401
