"""Call-graph construction, placement planning, object rendering and recovery analysis."""

from __future__ import annotations

import pytest

from kuberep.catalog import Catalog
from kuberep.errors import CapabilityError, ConfigError
from kuberep.safety import OWNED_LABEL_KEY, RUN_LABEL
from kuberep.scenarios import RUNNERS
from kuberep.scenarios.network import (
    ACCESS_LOG_MARKER,
    FORTIO_IMAGE,
    PROXY_PORT,
    build_graph,
    entry_url,
    fortio_load_args,
    plan_placement,
    render_client,
    render_service,
    resolve_target,
    run_suffix,
)
from kuberep.scenarios.resilience import latency_window, recovery_analysis, timeline

RUN = "20261204-080000-client-server-ab12cd"
NS = "kuberep-workloads"


def test_runners_registered():
    assert "network" in RUNNERS and "resilience" in RUNNERS


def test_run_suffix_is_dns_safe():
    assert run_suffix(RUN) == "ab12cd"
    assert run_suffix("X_Y") == "xy"


def test_graphs():
    cs = build_graph("client-server", 5, "s")
    assert [n.logical for n in cs] == ["svc0"] and cs[0].is_leaf
    chain = build_graph("chain", 3, "s")
    assert [n.downstream for n in chain] == [["svc1-s"], ["svc2-s"], []]
    assert [n.depth for n in chain] == [0, 1, 2]
    fan = build_graph("fanout", 4, "s")
    assert fan[0].downstream == ["svc1-s", "svc2-s", "svc3-s"]
    assert all(n.is_leaf and n.depth == 1 for n in fan[1:])
    with pytest.raises(ConfigError):
        build_graph("fanout", 1, "s")
    with pytest.raises(ConfigError):
        build_graph("mesh", 3, "s")


def test_resolve_target():
    chain = build_graph("chain", 3, "s")
    assert resolve_target(chain, "leaf").logical == "svc2"
    assert resolve_target(chain, "entry").logical == "svc0"
    assert resolve_target(chain, 1).logical == "svc1"
    assert resolve_target(chain, "svc1-s").logical == "svc1"
    with pytest.raises(ConfigError):
        resolve_target(chain, "svc9")


def test_cross_node_placement_crosses_every_hop():
    chain = build_graph("chain", 3, "s")
    plan = plan_placement(chain, "cross-node", ["w1", "w2"])
    hosts = [plan["client"]] + [plan[n.name] for n in chain]
    assert all(a != b for a, b in zip(hosts, hosts[1:], strict=False))
    fan = build_graph("fanout", 3, "s")
    plan = plan_placement(fan, "cross-node", ["w1", "w2"])
    assert plan["client"] == "w1" and plan["svc0-s"] == "w2" and plan["svc1-s"] == plan["svc2-s"] == "w1"
    same = plan_placement(chain, "same-node", ["w1", "w2"])
    assert set(same.values()) == {"w1"}
    assert set(plan_placement(chain, "any", []).values()) == {None}
    with pytest.raises(ConfigError):
        plan_placement(chain, "cross-node", ["only-one"])


def test_render_service_leaf_and_proxy():
    chain = build_graph("chain", 2, "s")
    dep, svc = render_service(chain[0], namespace=NS, run_id=RUN, replicas=2, host="w1")
    for obj in (dep, svc, dep["spec"]["template"]):
        assert obj["metadata"]["labels"][RUN_LABEL] == RUN
        assert obj["metadata"]["labels"][OWNED_LABEL_KEY] == "kuberep"
    c = dep["spec"]["template"]["spec"]["containers"][0]
    assert c["image"] == FORTIO_IMAGE
    assert c["args"][:3] == ["server", "-redirect-port", "disabled"]
    assert c["args"][3] == "-M" and c["args"][4] == f"{PROXY_PORT} http://svc1-s.{NS}.svc.cluster.local:80"
    assert svc["spec"]["ports"][0]["targetPort"] == PROXY_PORT
    assert dep["spec"]["replicas"] == 2
    assert dep["spec"]["template"]["spec"]["nodeSelector"] == {"kubernetes.io/hostname": "w1"}
    leaf_dep, leaf_svc = render_service(chain[1], namespace=NS, run_id=RUN)
    assert "-M" not in leaf_dep["spec"]["template"]["spec"]["containers"][0]["args"]
    assert leaf_svc["spec"]["ports"][0]["targetPort"] == 8080
    assert "nodeSelector" not in leaf_dep["spec"]["template"]["spec"]


def test_load_args_and_client_job():
    chain = build_graph("chain", 2, "s")
    url = entry_url(chain, NS, "5ms")
    assert url == f"http://svc0-s.{NS}.svc.cluster.local:80/echo?delay=5ms"
    assert entry_url(chain, NS, "0").endswith("/echo")
    args = fortio_load_args(url, qps=100, concurrency=4, duration_s=10, timeout_s=1.5, payload_bytes=64,
                            access_log=True)
    assert args[0] == "load" and args[-1] == url
    joined = " ".join(args)
    for frag in ("-qps 100", "-c 4", "-t 10s", "-timeout 1.5s", "-payload-size 64", "-json /results/fortio.json",
                 "-access-log-file /results/access.log", "-allow-initial-errors"):
        assert frag in joined
    assert "-payload-size" not in fortio_load_args(url, qps=0, concurrency=1, duration_s=1, timeout_s=1)
    job = render_client("load-s", namespace=NS, run_id=RUN, load_args=args, host="w2")
    spec = job["spec"]["template"]["spec"]
    assert job["spec"]["backoffLimit"] == 0 and spec["restartPolicy"] == "Never"
    assert spec["initContainers"][0]["args"] == args
    assert ACCESS_LOG_MARKER in spec["containers"][0]["command"][-1]
    assert spec["nodeSelector"] == {"kubernetes.io/hostname": "w2"}
    assert job["spec"]["template"]["metadata"]["labels"][RUN_LABEL] == RUN


def test_network_chaos_is_run_scoped():
    from kuberep.scenarios.network import SERVICE_LABEL, render_network_chaos

    obj = render_network_chaos("delay-s", namespace=NS, run_id=RUN, service="svc1-s", delay_ms=50, jitter_ms=2.5)
    assert obj["kind"] == "NetworkChaos" and obj["metadata"]["labels"][RUN_LABEL] == RUN
    sel = obj["spec"]["selector"]
    assert sel["namespaces"] == [NS]
    assert sel["labelSelectors"] == {SERVICE_LABEL: "svc1-s", RUN_LABEL: RUN}
    assert obj["spec"]["delay"] == {"latency": "50ms", "correlation": "0", "jitter": "2.5ms"}
    assert "duration" not in obj["spec"]  # active until the runner deletes it
    cat = Catalog.load()
    assert cat.scenario("latency-injection").spec.requires_components == ["chaos-mesh"]
    comp = cat.component("chaos-mesh").spec
    assert comp.install.values["chaosDaemon"]["runtime"] == "containerd"
    assert comp.install.values["images"]["registry"] == "ghcr.io"


def _req(t_s: float, ok: bool, lat: float = 0.001, code: str | None = None):
    return {"timestamp": int(t_s * 1e9), "ok": ok, "latency": lat, "details": code or ("200" if ok else "-1")}


def test_recovery_analysis():
    access = [_req(t / 10, True) for t in range(0, 50)]  # 0..4.9 s ok
    access += [_req(5.0 + t / 10, False, code="502") for t in range(0, 15)]  # 5.0..6.4 failures
    access += [_req(5.2, True)]  # one success interleaved (another connection)
    access += [_req(6.5 + t / 10, True, lat=0.002) for t in range(0, 40)]  # recovered until 10.4 s
    access.sort(key=lambda r: r["timestamp"])
    rec = recovery_analysis(access, int(4.95e9), steady_window_s=2)
    assert rec["failed_before_fault"] == 0
    assert rec["failed_after_fault"] == 15
    assert rec["error_codes_after_fault"] == {"502": 15}
    assert rec["first_error_s"] == pytest.approx(0.05, abs=1e-3)
    assert rec["error_window_s"] == pytest.approx(1.4, abs=1e-3)
    assert rec["time_to_first_success_s"] == pytest.approx(0.25, abs=1e-3)
    assert rec["recovery_time_s"] == pytest.approx(1.55, abs=1e-3)
    assert rec["recovered"]
    base = latency_window(access, None, int(4.95e9))
    assert base["count"] == 50 and base["p50_ms"] == pytest.approx(1.0)
    post = latency_window(access, int(6.5e9), None)
    assert post["p99_ms"] == pytest.approx(2.0)
    tl = timeline(access, int(5e9))
    assert sum(r["failed"] for r in tl) == 15 and tl[0]["t_rel_fault_s"] == -5.0


def test_recovery_not_confirmed_and_no_errors():
    access = [_req(t / 10, True) for t in range(0, 30)] + [_req(3.0 + t / 10, False) for t in range(0, 10)]
    access += [_req(4.05, True)]
    rec = recovery_analysis(access, int(2.9e9), steady_window_s=2)
    assert rec["recovery_time_s"] is None and not rec["recovered"]
    clean = recovery_analysis([_req(t / 10, True) for t in range(0, 30)], int(1e9))
    assert clean["failed_after_fault"] == 0 and clean["recovery_time_s"] == 0.0 and clean["first_error_s"] is None
    assert recovery_analysis([], 0) == {"requests": 0}


def test_catalog_entries_resolve():
    cat = Catalog.load()
    for name, graph in (("client-server", "client-server"), ("microservice-chain", "chain"),
                        ("microservice-fanout", "fanout"), ("cross-node", "client-server"),
                        ("pod-kill-recovery", "chain"), ("service-outage-recovery", "chain")):
        sc = cat.scenario(name)
        assert {"real-network", "real-containers"} <= {c.value for c in sc.spec.requires_capabilities}
        for smoke in (False, True):
            assert sc.resolve_parameters(None, smoke=smoke)["graph"] == graph
    assert cat.scenario("cross-node").resolve_parameters(None)["placement"] == "cross-node"
    for prof in ("network-research", "resilience-testing"):
        p = cat.profile(prof)
        assert p.spec.backend == "kind" and p.spec.topology.profile == "three-node-dev"
        for s in p.spec.scenarios:
            cat.scenario(s)


def test_network_scenario_rejected_on_kwok(tmp_path, monkeypatch):
    """A network scenario can never 'run' on KWOK virtual nodes: rejected before touching a cluster."""
    monkeypatch.setenv("KUBEREP_HOME", str(tmp_path))
    from kuberep.lab import Lab

    lab = Lab("scheduler-large-scale", name="kwok-f")
    for scenario in ("client-server", "cross-node", "pod-kill-recovery"):
        with pytest.raises(CapabilityError, match="real-containers"):
            lab.run(scenario, smoke=True)


def test_cli_run_on_kwok_env_is_rejected(tmp_path, monkeypatch):
    monkeypatch.setenv("KUBEREP_HOME", str(tmp_path))
    from typer.testing import CliRunner

    from kuberep.cli import app
    from kuberep.state import EnvState

    st = EnvState(name="kwok-f", profile="scheduler-large-scale", backend="kwok", cluster_name="kuberep-kwok-f",
                  kubeconfig=str(tmp_path / "kc"), status="ready")
    st.save()
    res = CliRunner().invoke(app, ["run", "--scenario", "client-server", "--env", "kwok-f", "--smoke"])
    assert res.exit_code != 0
    assert isinstance(res.exception, CapabilityError)
    assert "real-network" in str(res.exception) and "kwok" in str(res.exception)
