"""Backend integration tests: real kind / kwokctl clusters (slow; `pytest -m integration`).

Every test module runs with a throwaway HOME (containing a fake *remote* default kubeconfig),
a throwaway KUBECONFIG and a temporary KUBEREP_HOME; the module asserts at the end that both
fake default kubeconfigs are byte-identical (Acceptance I: default contexts never modified).
The developer's real kubeconfig is never read or written.

Cluster names get the suffix from KUBEREP_TEST_SUFFIX (default: random) so concurrent runs on
a shared Docker host never collide. At most one cluster per backend group exists at a time.
"""

from __future__ import annotations

import hashlib
import json
import os
import secrets
import shutil
import signal
import subprocess
import sys
import time
from collections.abc import Iterator
from pathlib import Path

import pytest

pytestmark = pytest.mark.integration

FIXTURE_CATALOG = Path(__file__).resolve().parent.parent / "fixtures" / "infra-catalog"
SUFFIX = os.environ.get("KUBEREP_TEST_SUFFIX") or secrets.token_hex(2)
FAKE_REMOTE = """apiVersion: v1
kind: Config
clusters:
- name: prod-remote
  cluster: {server: "https://prod.example.invalid:6443"}
contexts:
- name: prod
  context: {cluster: prod-remote, user: prod-user}
current-context: prod
users:
- name: prod-user
  user: {token: fake-token}
"""


def _need(*tools: str) -> None:
    missing = [t for t in tools if shutil.which(t) is None]
    if missing:
        pytest.skip(f"missing tools: {missing}")
    if subprocess.run(["docker", "info"], capture_output=True).returncode != 0:
        pytest.skip("docker not reachable")


def _sha(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def _containers(label: str) -> list[str]:
    out = subprocess.run(["docker", "ps", "-a", "--filter", f"label={label}", "--format", "{{.Names}}"],
                         capture_output=True, text=True).stdout
    return out.split()


REPO = Path(__file__).resolve().parents[2]


@pytest.fixture(scope="module")
def iso() -> Iterator[Path]:
    """Isolated HOME/KUBECONFIG/KUBEREP_HOME for the whole module; checks default kubeconfigs.

    The directory must be visible inside the Docker VM (kwokctl bind-mounts certificates from
    KUBEREP_HOME), so the system temp dir (/var/folders on macOS) cannot be used; default is the
    git-ignored ``.kuberep/`` of the checkout, override with KUBEREP_TEST_TMPDIR.
    """
    base = Path(os.environ.get("KUBEREP_TEST_TMPDIR") or REPO / ".kuberep")
    tmp = base / f"it-{SUFFIX}-{secrets.token_hex(3)}"
    tmp.mkdir(parents=True)
    real_docker_config = Path(os.environ.get("DOCKER_CONFIG") or Path.home() / ".docker")
    home = tmp / "home"
    (home / ".kube").mkdir(parents=True)
    default_kc, alt_kc = home / ".kube" / "config", home / ".kube" / "alt-config"
    default_kc.write_text(FAKE_REMOTE)
    alt_kc.write_text(FAKE_REMOTE)
    before = (_sha(default_kc), _sha(alt_kc))
    with pytest.MonkeyPatch.context() as mp:
        mp.setenv("HOME", str(home))
        mp.setenv("KUBECONFIG", str(alt_kc))
        mp.setenv("KUBEREP_HOME", str(tmp / "kuberep-home"))
        mp.setenv("KUBEREP_CATALOG_PATH", str(FIXTURE_CATALOG))
        mp.delenv("KUBEREP_ENV", raising=False)
        if real_docker_config.is_dir():
            mp.setenv("DOCKER_CONFIG", str(real_docker_config))  # keep the docker context (e.g. colima)
        yield tmp
    assert (_sha(default_kc), _sha(alt_kc)) == before, "default kubeconfig files were modified"
    shutil.rmtree(tmp, ignore_errors=True)


def _cli(*args: str, timeout: float = 900) -> subprocess.CompletedProcess[str]:
    return subprocess.run([sys.executable, "-m", "kuberep.cli", *args], capture_output=True, text=True,
                          timeout=timeout, env=dict(os.environ))


def _wait(pred, timeout: float = 60, interval: float = 1) -> bool:  # noqa: ANN001
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if pred():
            return True
        time.sleep(interval)
    return pred()


def _run_labelled(lab, kinds: str = "jobs,pods") -> int:  # noqa: ANN001
    proc = lab.kube.kubectl("get", kinds, "-n", "kuberep-workloads", "-l", "kuberep.dev/run", "--no-headers",
                            check=False)
    return len([x for x in proc.stdout.splitlines() if x.strip()])


# =========================================================================== kwok


@pytest.fixture(scope="module")
def kwok_lab(iso: Path) -> Iterator:
    _need("docker", "kwokctl", "kubectl")
    from kuberep import Lab

    lab = Lab("infra-kwok-small", name=f"itkw-{SUFFIX}", persistent=True).up()
    label = lab.backend.container_label
    try:
        yield lab
    finally:
        from kuberep.lab import Lab as L

        L.attach(lab.name).down()
        assert _containers(label) == []


def test_kwok_ready_owned_and_isolated(kwok_lab) -> None:  # noqa: ANN001
    from kuberep.safety import api_servers

    lab = kwok_lab
    assert len(lab.kube.nodes()) == 5
    assert lab.kube.read_env_marker() == {"env": lab.name, "uid": lab.state.uid}
    assert all("127.0.0.1" in s for s in api_servers(lab.kubeconfig))
    lab.backend.assert_owns_api_port()
    assert lab.kube.server_version() == lab.state.kubernetes_version == "v1.36.1"


def test_kwok_catalog_virtual_topologies_visible_via_api(kwok_lab) -> None:  # noqa: ANN001
    """Every catalog topology with virtual pools: nodes carry advertised capacity, labels, taints."""
    from kuberep.catalog import Catalog
    from kuberep.topology import kwok_nodes

    kube = kwok_lab.kube
    cat = Catalog.load()
    for name, topo in sorted(cat.topologies.items()):
        spec = topo.spec
        if not spec.virtual_pools:
            continue
        want = kwok_nodes(spec)
        # unique names: pools of different topologies (and of the env itself) share kwok-<pool>-<i>
        for w in want:
            w["metadata"]["name"] = f"t-{name}-{w['metadata']['name']}"[:63]
            w["metadata"]["labels"]["kubernetes.io/hostname"] = w["metadata"]["name"]
        kube.apply_objects(want)
        try:
            names = {n["metadata"]["name"] for n in want}
            assert _wait(lambda names=names: sum(
                1 for n in kube.nodes() if n.metadata.name in names and any(
                    c.type == "Ready" and c.status == "True" for c in n.status.conditions or [])) == len(names),
                timeout=120), f"{name}: virtual nodes not Ready"
            live = {n.metadata.name: n for n in kube.nodes() if n.metadata.name in names}
            for w in want:
                n = live[w["metadata"]["name"]]
                for k, v in w["metadata"]["labels"].items():
                    assert n.metadata.labels.get(k) == v, (name, k)
                for k, v in w["status"]["allocatable"].items():
                    assert str(n.status.allocatable.get(k)) == str(v), (name, k)
                    assert str(n.status.capacity.get(k)) == str(v), (name, k)
                taints = [{"key": t.key, "value": t.value or "", "effect": t.effect} for t in n.spec.taints or []
                          if not t.key.startswith("node.kubernetes.io/")]  # transient lifecycle taints
                assert taints == w["spec"]["taints"], name
        finally:
            kube.kubectl("delete", "node", *sorted({n["metadata"]["name"] for n in want}), "--wait=false",
                         check=False)


def test_kwok_attach_across_processes(kwok_lab) -> None:  # noqa: ANN001
    from kuberep import Lab

    proc = _cli("status", "-e", kwok_lab.name, "--json")
    assert proc.returncode == 0, proc.stderr
    st = json.loads(proc.stdout)
    assert st["status"] == "ready" and st["nodes"]["total"] == 5 and st["uid"] == kwok_lab.state.uid
    again = Lab.attach(kwok_lab.name)
    assert again.backend_name == "kwok" and again.topology == kwok_lab.topology
    assert len(again.kube.nodes()) == 5


def test_kwok_stop_start(kwok_lab) -> None:  # noqa: ANN001
    lab = kwok_lab
    lab.stop()
    assert lab.state.status == "stopped"
    running = subprocess.run(["docker", "ps", "--filter", f"label={lab.backend.container_label}", "-q"],
                             capture_output=True, text=True).stdout.split()
    assert running == []
    proc = _cli("start", "-e", lab.name)  # resume from another process
    assert proc.returncode == 0, proc.stderr
    from kuberep import Lab

    lab2 = Lab.attach(lab.name)
    assert lab2.state.status == "ready" and lab2.kube.nodes_ready(5)
    lab.state = lab2.state
    lab._kube = None


def test_kwok_reset_and_run_cleanup_keep_unowned_objects(kwok_lab) -> None:  # noqa: ANN001
    lab = kwok_lab
    k = lab.kube
    k.kubectl("create", "namespace", "user-owned")
    k.kubectl("create", "configmap", "user-cm", "-n", "user-owned", "--from-literal=a=b")
    k.kubectl("create", "configmap", "user-cm", "-n", "kuberep-workloads", "--from-literal=a=b")
    res = lab.run("scale-arrivals", smoke=True, seed=3, parameters={"jobs": 5})
    assert res.status in ("succeeded", "timeout", "failed")
    assert _wait(lambda: _run_labelled(lab) == 0, 60)
    assert k.kubectl("get", "configmap", "user-cm", "-n", "kuberep-workloads", check=False).returncode == 0
    lab.reset()
    assert k.kubectl("get", "configmap", "user-cm", "-n", "user-owned", check=False).returncode == 0
    assert k.namespace_exists("kuberep-workloads")  # recreated, owned
    k.kubectl("delete", "namespace", "user-owned", "--wait=false")


def test_kwok_run_timeout_collects_diagnostics_and_cleans_up(kwok_lab, iso: Path) -> None:  # noqa: ANN001
    lab = kwok_lab
    lab.results_dir = iso / "results"
    res = lab.run("scale-arrivals", seed=1, parameters={"jobs": 40}, timeout=2)
    assert res.status == "timeout", res.error
    run_dir = next((iso / "results").glob(f"{res.id}*"))
    assert (run_dir / "diagnostics" / "pods.txt").exists()
    assert _wait(lambda: _run_labelled(lab) == 0, 90)


def test_kwok_sigint_interrupts_run_and_cleans_up(kwok_lab, iso: Path) -> None:  # noqa: ANN001
    lab = kwok_lab
    results = iso / "results-int"
    p = subprocess.Popen([sys.executable, "-m", "kuberep.cli", "run", "-s", "resource-exhaustion", "-p", "jobs=20",
                          "--seed", "1", "-e", lab.name, "--results", str(results)],
                         stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, env=dict(os.environ))
    assert _wait(lambda: _run_labelled(lab, "pods") > 2, 120), "workload never started"
    p.send_signal(signal.SIGINT)
    out, _ = p.communicate(timeout=300)
    assert p.returncode == 130, out
    summary = json.loads(next(results.glob("*/summary.json")).read_text())
    assert summary["status"] == "interrupted"
    assert _wait(lambda: _run_labelled(lab) == 0, 90)


def test_kwok_other_home_cannot_adopt_or_destroy(kwok_lab, iso: Path, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: ANN001
    from kuberep import Lab
    from kuberep.errors import SafetyError

    monkeypatch.setenv("KUBEREP_HOME", str(iso / "other-home"))
    intruder = Lab("infra-kwok-small", name=kwok_lab.name)
    with pytest.raises(SafetyError, match="not recorded"):
        intruder.up()
    assert kwok_lab.backend.exists()  # untouched


def test_kwok_uid_mismatch_blocks_down(kwok_lab) -> None:  # noqa: ANN001
    from kuberep import Lab
    from kuberep.errors import SafetyError

    kwok_lab.kube.write_env_marker("someone-else", "0" * 32)
    try:
        with pytest.raises(SafetyError, match="belongs to another"):
            Lab.attach(kwok_lab.name).down()
        assert kwok_lab.backend.exists()
    finally:
        kwok_lab.kube.write_env_marker(kwok_lab.name, kwok_lab.state.uid)


def test_kwok_failed_up_leaves_no_containers(iso: Path) -> None:
    _need("docker", "kwokctl", "kubectl")
    from kuberep import Lab
    from kuberep.errors import ComponentError
    from kuberep.state import EnvState

    lab = Lab("infra-kwok-broken", name=f"itkb-{SUFFIX}")
    with pytest.raises(ComponentError):
        lab.up()
    assert _containers(lab.backend.container_label) == []
    assert EnvState.load(lab.name).status == "destroyed"
    assert (lab.state.dir / "failed-diagnostics" / "nodes.txt").exists()


def test_scheduler_large_scale_ephemeral_context_manager(iso: Path) -> None:
    """Acceptance C on the real profile: ephemeral env, real scheduling on 50 virtual nodes, cleanup."""
    _need("docker", "kwokctl", "kubectl")
    from kuberep import Lab

    with Lab("scheduler-large-scale", name=f"itsls-{SUFFIX}", results_dir=iso / "results-sls") as lab:
        label = lab.backend.container_label
        assert len(lab.kube.nodes()) == 50 and lab.created
        res = lab.run("scale-arrivals", smoke=True, seed=42)
        placed = {m.name: m for m in res.metrics}["placement_by_pool"]
        assert placed.provenance == "measured" and sum(placed.value.values()) > 0
    assert _containers(label) == []


def test_kwok_kubernetes_version_selection(iso: Path) -> None:
    _need("docker", "kwokctl", "kubectl")
    from kuberep import Lab

    with Lab("infra-kwok-small", name=f"itkv-{SUFFIX}", kubernetes_version="1.35.5") as lab:
        assert lab.kube.server_version() == "v1.35.5"
        assert lab.state.kubernetes_version == "v1.35.5"


# =========================================================================== kind


@pytest.fixture(scope="module")
def kind_lab(iso: Path) -> Iterator:
    _need("docker", "kind", "kubectl")
    from kuberep import Lab

    lab = Lab("infra-kind-single", name=f"itkd-{SUFFIX}", persistent=True).up()
    label = lab.backend.container_label
    try:
        yield lab
    finally:
        from kuberep.lab import Lab as L

        L.attach(lab.name).down()
        assert _containers(label) == []


def test_kind_single_node_ready_with_pinned_image(kind_lab) -> None:  # noqa: ANN001
    from kuberep.backends.kind import DEFAULT_KUBERNETES_VERSION

    k = kind_lab.kube
    assert k.server_version() == DEFAULT_KUBERNETES_VERSION
    node = k.nodes()[0]
    assert node.metadata.labels["kuberep.dev/pool"] == "system"
    assert node.metadata.labels["kuberep.dev/node-kind"] == "system"
    k.kubectl("run", "it-pause", "-n", "kuberep-workloads", "--image=registry.k8s.io/pause:3.10", "--restart=Never")
    k.kubectl("wait", "-n", "kuberep-workloads", "pod/it-pause", "--for=condition=Ready", "--timeout=180s",
              timeout=240)
    k.kubectl("delete", "-n", "kuberep-workloads", "pod/it-pause", "--wait=false")


def test_kind_stop_start(kind_lab) -> None:  # noqa: ANN001
    kind_lab.stop()
    assert subprocess.run(["docker", "ps", "--filter", f"label={kind_lab.backend.container_label}", "-q"],
                          capture_output=True, text=True).stdout.split() == []
    kind_lab.start()
    assert kind_lab.state.status == "ready" and kind_lab.kube.nodes_ready(1)


def test_existing_backend_registration_never_destroys(kind_lab, iso: Path) -> None:  # noqa: ANN001
    import yaml

    from kuberep import Lab
    from kuberep.errors import SafetyError

    ctx = yaml.safe_load(Path(kind_lab.kubeconfig).read_text())["current-context"]
    name = f"itex-{SUFFIX}"
    assert _cli("up", "infra-kind-single", "--name", name, "--kubeconfig", kind_lab.kubeconfig, "--context", ctx
                ).returncode == 4  # no --allow-existing
    proc = _cli("up", "infra-kind-single", "--name", name, "--kubeconfig", kind_lab.kubeconfig, "--context", ctx,
                "--allow-existing")
    assert proc.returncode == 0, proc.stderr
    ex = Lab.attach(name)
    assert ex.backend_name == "existing" and len(ex.kube.nodes()) == 1
    with pytest.raises(SafetyError):
        ex.stop()
    proc = _cli("down", "-e", name, "-y")
    assert proc.returncode == 0, proc.stderr
    assert kind_lab.backend.exists() and kind_lab.kube.nodes_ready(1)


def test_kind_failed_up_leaves_no_containers(iso: Path) -> None:
    _need("docker", "kind", "kubectl")
    from kuberep import Lab
    from kuberep.errors import ComponentError

    lab = Lab("infra-kind-broken", name=f"itkb2-{SUFFIX}")
    with pytest.raises(ComponentError):
        lab.up()
    assert _containers(lab.backend.container_label) == []


def test_kind_three_node_pool_labels_and_taints(iso: Path) -> None:
    _need("docker", "kind", "kubectl")
    from kuberep import Lab

    topo = {"parameters": {"worker-b.taints": [{"key": "dedicated", "value": "batch"}]}}
    with Lab("infra-kind-three", name=f"itk3-{SUFFIX}", topology=topo) as lab:
        nodes = {n.metadata.labels["kuberep.dev/pool"]: n for n in lab.kube.nodes()}
        assert set(nodes) == {"system", "worker-a", "worker-b"}
        assert nodes["worker-a"].metadata.labels["topology.kubernetes.io/zone"] == "zone-a"
        assert nodes["worker-b"].metadata.labels["kuberep.dev/node-kind"] == "real"
        assert [(t.key, t.value) for t in nodes["worker-b"].spec.taints or []] == [("dedicated", "batch")]


# =========================================================================== hybrid


def test_hybrid_virtual_nodes_and_system_daemonsets(iso: Path) -> None:
    _need("docker", "kind", "kubectl")
    from kuberep import Lab

    with Lab("infra-hybrid", name=f"ithy-{SUFFIX}") as lab:
        k = lab.kube
        nodes = k.nodes()
        virtual = [n for n in nodes if n.metadata.labels.get("kuberep.dev/node-kind") == "virtual"]
        assert len(nodes) == 11 and len(virtual) == 10
        pods = k.core.list_namespaced_pod("kube-system").items
        on_virtual = [p.metadata.name for p in pods if p.spec.node_name in {n.metadata.name for n in virtual}]
        assert on_virtual == [], f"system pods on KWOK nodes: {on_virtual}"
        res = lab.run("batch-burst", smoke=True, seed=1)
        placed = {m.name: m for m in res.metrics}["placement_by_pool"].value
        assert set(placed) <= {"virt"} and sum(placed.values()) > 0
