"""External components (Docker Compose next to the cluster) and the observability handler, offline."""

from __future__ import annotations

import base64
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import yaml

from kuberep.catalog import Catalog
from kuberep.components import external as ext
from kuberep.errors import ComponentError, ConfigError

KWOK_CONTAINERS = ["kwok-kuberep-t-etcd", "kwok-kuberep-t-kube-apiserver", "kwok-kuberep-t-kube-scheduler",
                   "kwok-kuberep-t-kube-controller-manager", "kwok-kuberep-t-kwok-controller"]


def _comp() -> Any:
    return Catalog.load(project=False).component("observability")


def test_catalog_entry_is_external() -> None:
    comp = _comp()
    assert ext.is_external(comp) and comp.spec.install.handler == "observability"
    assert ext.handler_for(comp) is ext.HANDLERS["observability"]


def test_unknown_handler() -> None:
    comp = _comp().model_copy(deep=True)
    comp.spec.install.handler = "nope"
    with pytest.raises(ConfigError, match="unknown external handler 'nope'"):
        ext.handler_for(comp)


def test_kwok_targets_cover_the_control_plane() -> None:
    api, jobs = ext.scrape_targets("kwok", KWOK_CONTAINERS)
    assert api == "kwok-kuberep-t-kube-apiserver"
    targets = {j["job_name"]: j["static_configs"][0]["targets"][0] for j in jobs if "static_configs" in j}
    usage = next(j for j in jobs if j["job_name"] == "kwok-usage")
    assert usage["http_sd_configs"][0]["url"] == "http://kwok-kuberep-t-kwok-controller:10247/discovery/prometheus"
    assert targets == {
        "prometheus": "localhost:9090",
        "kube-apiserver": "kwok-kuberep-t-kube-apiserver:6443",
        "kube-scheduler": "kwok-kuberep-t-kube-scheduler:10259",
        "kube-controller-manager": "kwok-kuberep-t-kube-controller-manager:10257",
        "kwok-controller": "kwok-kuberep-t-kwok-controller:10247",
    }
    apiserver = next(j for j in jobs if j["job_name"] == "kube-apiserver")
    assert apiserver["tls_config"]["server_name"] == "localhost"
    assert "insecure_skip_verify" not in apiserver["tls_config"]  # the API server certificate is verified


def test_kind_targets_are_the_api_server_only() -> None:
    api, jobs = ext.scrape_targets("kind", ["kuberep-x-control-plane", "kuberep-x-worker"])
    assert api == "kuberep-x-control-plane"
    assert [j["job_name"] for j in jobs] == ["prometheus", "kube-apiserver"]


def test_hybrid_scrapes_kwok_through_the_node_port() -> None:
    api, jobs = ext.scrape_targets("hybrid", ["kuberep-x-control-plane", "kuberep-x-worker"])
    assert api == "kuberep-x-control-plane"
    assert [j["job_name"] for j in jobs] == ["prometheus", "kube-apiserver", "kwok-controller", "kwok-usage"]
    kwok = "kuberep-x-control-plane:32247"
    assert jobs[2]["static_configs"] == [{"targets": [kwok]}]
    usage = jobs[3]
    assert usage["http_sd_configs"][0]["url"] == f"http://{kwok}/discovery/prometheus"
    # discovery reports the pod IP, which the docker network cannot reach
    assert {"target_label": "__address__", "replacement": kwok} in usage["relabel_configs"]


def test_node_port_matches_the_service_file() -> None:
    import yaml

    from kuberep.backends.hybrid import KWOK_METRICS_NODEPORT, KWOK_METRICS_SERVICE

    svc = yaml.safe_load(KWOK_METRICS_SERVICE.read_text())
    assert svc["spec"]["ports"][0]["nodePort"] == KWOK_METRICS_NODEPORT
    assert svc["spec"]["selector"] == {"app": "kwok-controller"}


def test_existing_backend_refused() -> None:
    with pytest.raises(ConfigError, match="not supported on backend 'existing'"):
        ext.scrape_targets("existing", [])


def test_missing_api_container() -> None:
    with pytest.raises(ComponentError, match="API server container"):
        ext.scrape_targets("kwok", ["kwok-kuberep-t-etcd"])


def test_render_compose_is_loopback_only(tmp_path: Path) -> None:
    lab = SimpleNamespace(name="t", backend_name="kwok", state=SimpleNamespace(uid="u1"))
    _, jobs = ext.scrape_targets("kwok", KWOK_CONTAINERS)
    ext.render_observability(lab, _comp(), tmp_path, "kwok-kuberep-t", jobs)  # type: ignore[arg-type]
    doc = yaml.safe_load((tmp_path / "compose.yaml").read_text())
    for svc in doc["services"].values():
        assert all(p.startswith("127.0.0.1:") for p in svc["ports"])
        assert svc["labels"]["kuberep.dev/env"] == "t" and svc["labels"]["kuberep.dev/uid"] == "u1"
    assert doc["services"]["prometheus"]["image"] == "prom/prometheus:v3.12.0"
    assert doc["services"]["grafana"]["image"] == "grafana/grafana:12.4.0"
    assert doc["networks"]["cluster"] == {"external": True, "name": "kwok-kuberep-t"}
    prom = yaml.safe_load((tmp_path / "prometheus" / "prometheus.yaml").read_text())
    assert prom["global"]["external_labels"] == {"kuberep_env": "t", "kuberep_backend": "kwok"}
    assert len(prom["scrape_configs"]) == 6
    ds = yaml.safe_load((tmp_path / "grafana" / "datasources" / "prometheus.yaml").read_text())
    assert ds["datasources"][0]["url"] == "http://prometheus:9090"


def _kubeconfig(tmp_path: Path, *, embedded: bool) -> Path:
    if embedded:
        cluster = {"server": "https://127.0.0.1:1", "certificate-authority-data": base64.b64encode(b"CA").decode()}
        user = {"client-certificate-data": base64.b64encode(b"CRT").decode(),
                "client-key-data": base64.b64encode(b"KEY").decode()}
    else:
        (tmp_path / "pki").mkdir()
        for n, v in (("ca.crt", b"CA"), ("admin.crt", b"CRT"), ("admin.key", b"KEY")):
            (tmp_path / "pki" / n).write_bytes(v)
        cluster = {"server": "https://127.0.0.1:1", "certificate-authority": "pki/ca.crt"}
        user = {"client-certificate": str(tmp_path / "pki" / "admin.crt"), "client-key": "pki/admin.key"}
    kc = tmp_path / "kubeconfig"
    kc.write_text(yaml.safe_dump({"clusters": [{"name": "c", "cluster": cluster}],
                                  "users": [{"name": "u", "user": user}]}))
    return kc


@pytest.mark.parametrize("embedded", [True, False])
def test_cluster_credentials(tmp_path: Path, embedded: bool) -> None:
    out = tmp_path / "certs"
    ext.cluster_credentials(_kubeconfig(tmp_path, embedded=embedded), out)
    assert {p.name: p.read_bytes() for p in out.iterdir()} == {"ca.crt": b"CA", "client.crt": b"CRT",
                                                               "client.key": b"KEY"}


def test_credentials_missing(tmp_path: Path) -> None:
    kc = tmp_path / "kubeconfig"
    kc.write_text(yaml.safe_dump({"clusters": [{"name": "c", "cluster": {"server": "x"}}],
                                  "users": [{"name": "u", "user": {"token": "t"}}]}))
    with pytest.raises(ConfigError, match="certificate-authority"):
        ext.cluster_credentials(kc, tmp_path / "certs")


def test_http_get_is_loopback_only() -> None:
    with pytest.raises(ConfigError, match="non-loopback"):
        ext.http_get("http://example.com/")


class FakeHandler:
    def __init__(self) -> None:
        self.calls: list[str] = []
        self.fail_check = False

    def install(self, lab: Any, comp: Any) -> dict[str, str]:
        self.calls.append("install")
        return {"svc": "http://127.0.0.1:1"}

    def uninstall(self, lab: Any, comp: Any) -> None:
        self.calls.append("uninstall")

    def stop(self, lab: Any, comp: Any) -> None:
        self.calls.append("stop")

    def start(self, lab: Any, comp: Any) -> None:
        self.calls.append("start")

    def check(self, lab: Any, comp: Any, *, functional: bool) -> str:
        self.calls.append(f"check:{functional}")
        if self.fail_check:
            raise ComponentError("not scraping")
        return "fine"


@pytest.fixture
def fake(isolated_home: Path, monkeypatch: pytest.MonkeyPatch) -> FakeHandler:
    h = FakeHandler()
    monkeypatch.setitem(ext.HANDLERS, "observability", h)
    monkeypatch.setenv("KUBEREP_PROJECT_DIR", "none")
    monkeypatch.delenv("KUBEREP_CATALOG_PATH", raising=False)
    return h


def _lab() -> Any:
    from kuberep.lab import Lab

    return Lab("scheduler-large-scale", name="obs")


def test_lab_install_records_endpoints(fake: FakeHandler) -> None:
    lab = _lab()
    rep = lab.install_component("observability")
    assert fake.calls == ["install", "check:True"]
    assert rep.functional == "fine"
    assert lab.state.endpoints == {"observability": {"svc": "http://127.0.0.1:1"}}
    assert "observability" in lab.state.components
    assert lab.status()["endpoints"] == {"observability": {"svc": "http://127.0.0.1:1"}}


def test_lab_install_failure_cleans_up(fake: FakeHandler) -> None:
    fake.fail_check = True
    lab = _lab()
    with pytest.raises(ComponentError):
        lab.install_component("observability")
    assert fake.calls == ["install", "check:True", "uninstall"]
    assert lab.state.endpoints == {} and "observability" not in lab.state.components


def test_lab_remove_and_lifecycle_hooks(fake: FakeHandler, monkeypatch: pytest.MonkeyPatch) -> None:
    lab = _lab()
    lab.install_component("observability")
    fake.calls.clear()
    lab._external_each("stop")
    lab._external_each("start")
    assert fake.calls == ["stop", "start"]
    lab.remove_component("observability")
    assert fake.calls[-1] == "uninstall" and lab.state.endpoints == {}


def test_lifecycle_hook_failures_are_not_fatal(fake: FakeHandler, monkeypatch: pytest.MonkeyPatch) -> None:
    lab = _lab()
    lab.install_component("observability")

    def boom(*a: Any, **k: Any) -> None:
        raise RuntimeError("docker gone")

    monkeypatch.setattr(fake, "stop", boom)
    lab._external_each("stop")  # logged, not raised


def test_verify_uses_the_handler(fake: FakeHandler) -> None:
    from kuberep.verify import _component_check

    lab = _lab()
    lab.install_component("observability")
    fake.calls.clear()
    assert _component_check(lab, "observability", quick=True).ok
    assert fake.calls == ["check:False"]
    fake.fail_check = True
    c = _component_check(lab, "observability", quick=False)
    assert not c.ok and c.detail == "not scraping" and c.fix == "kuberep component install observability -e obs"
