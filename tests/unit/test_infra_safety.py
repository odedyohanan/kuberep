"""Safety functions (Acceptance I, unit level)."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from kuberep import tools
from kuberep.errors import SafetyError
from kuberep.safety import (
    OWNED_LABELS,
    assert_isolated_kubeconfig,
    assert_local_cluster,
    assert_owned,
    default_kubeconfig_paths,
)

from .infra_fixtures import local_kubeconfig


@pytest.mark.parametrize("host", ["127.0.0.1", "localhost", "[::1]", "127.1.2.3"])
def test_loopback_kubeconfigs_accepted(tmp_path: Path, host: str) -> None:
    kc = tmp_path / "kc"
    kc.write_text(local_kubeconfig(host=host))
    assert_local_cluster(kc)


@pytest.mark.parametrize("host", ["10.0.0.5", "prod.example.invalid", "192.168.1.10", "0.0.0.0"])
def test_non_loopback_kubeconfigs_rejected(tmp_path: Path, host: str) -> None:
    kc = tmp_path / "kc"
    kc.write_text(local_kubeconfig(host=host))
    with pytest.raises(SafetyError, match="non-local API server") as ei:
        assert_local_cluster(kc)
    assert ei.value.exit_code == 4


def test_mixed_kubeconfig_rejected(tmp_path: Path) -> None:
    kc = tmp_path / "kc"
    kc.write_text(local_kubeconfig(extra_remote=True))
    with pytest.raises(SafetyError):
        assert_local_cluster(kc)


def test_empty_kubeconfig_rejected(tmp_path: Path) -> None:
    kc = tmp_path / "kc"
    kc.write_text("apiVersion: v1\nkind: Config\nclusters: []\n")
    with pytest.raises(SafetyError, match="no clusters"):
        assert_local_cluster(kc)


def test_default_kubeconfig_paths_refused(isolated_home: Path) -> None:
    paths = default_kubeconfig_paths()
    assert isolated_home / ".kube" / "config" in paths
    assert Path(os.environ["KUBECONFIG"]).resolve() in paths
    for p in paths:
        with pytest.raises(SafetyError, match="default kubeconfig"):
            assert_isolated_kubeconfig(p)
    assert_isolated_kubeconfig(isolated_home / "elsewhere")


def test_kuberep_env_kubeconfig_in_kubeconfig_env_is_not_default(isolated_home: Path,
                                                                 monkeypatch: pytest.MonkeyPatch) -> None:
    from kuberep.state import envs_dir

    own = envs_dir() / "dev" / "kubeconfig"
    user = isolated_home / "work" / "config"
    monkeypatch.setenv("KUBECONFIG", os.pathsep.join([str(own), str(user)]))
    paths = default_kubeconfig_paths()
    assert own.resolve() not in paths and user.resolve() in paths
    assert_isolated_kubeconfig(own)
    with pytest.raises(SafetyError):
        assert_isolated_kubeconfig(user)


def test_kube_refuses_default_kubeconfig(isolated_home: Path) -> None:
    from kuberep.kube import Kube

    with pytest.raises(SafetyError):
        Kube(isolated_home / ".kube" / "config")


def test_assert_owned() -> None:
    assert_owned(dict(OWNED_LABELS), "ns x")
    for labels in (None, {}, {"kuberep.dev/owned-by": "someone"}):
        with pytest.raises(SafetyError, match="not labelled"):
            assert_owned(labels, "ns x")


def test_subprocesses_never_see_the_users_kubeconfig(isolated_home: Path) -> None:
    proc = tools.run(["sh", "-c", 'printf %s "$KUBECONFIG"'], quiet=True)
    assert proc.stdout == tools.isolated_kubeconfig_env()
    assert proc.stdout != os.environ["KUBECONFIG"]
    assert not Path(proc.stdout).exists()
    # explicit env still wins (e.g. kwokctl's KWOK_WORKDIR)
    proc = tools.run(["sh", "-c", 'printf %s "$KWOK_WORKDIR"'], env={"KWOK_WORKDIR": "/x"}, quiet=True)
    assert proc.stdout == "/x"


def test_ensure_namespace_refuses_unowned_existing_namespace() -> None:
    from kubernetes.client.rest import ApiException

    from kuberep.kube import Kube

    class Core:
        def create_namespace(self, body):  # noqa: ANN001
            raise ApiException(status=409)

        def read_namespace(self, name):  # noqa: ANN001
            class M:
                class metadata:  # noqa: N801
                    labels = {"team": "theirs"}

            return M

    k = Kube.__new__(Kube)
    k.core = Core()
    with pytest.raises(SafetyError, match="not labelled"):
        k.ensure_namespace("kuberep-workloads")


def test_cluster_prefix_enforced(tmp_path: Path) -> None:
    from kuberep.backends.kind import KindBackend
    from kuberep.backends.kwok import KwokBackend
    from kuberep.config import TopologySpec
    from kuberep.state import EnvState

    for cls in (KindBackend, KwokBackend):
        st = EnvState(name="x", profile="p", backend=cls.NAME, cluster_name="prod-cluster",
                      kubeconfig=str(tmp_path / "kc"))
        with pytest.raises(SafetyError, match="prefix"):
            cls(st, TopologySpec(pools=[]))




def test_subprocess_caches_stay_out_of_the_users_home(isolated_home: Path) -> None:
    """QA-017: kubectl's discovery cache and helm's cache live under KUBEREP_HOME/cache."""
    proc = tools.run(["sh", "-c", 'printf "%s|%s" "$KUBECACHEDIR" "$HELM_CACHE_HOME"'], quiet=True)
    kube_cache, helm_cache = proc.stdout.split("|")
    kuberep_home = Path(os.environ["KUBEREP_HOME"]).resolve()
    for p in (kube_cache, helm_cache):
        assert Path(p).resolve().is_relative_to(kuberep_home)
        assert not Path(p).resolve().is_relative_to(isolated_home / ".kube")


def test_kwok_loopback_docker_shim_rewrites_only_unbound_publish_flags(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """QA-002: kwokctl's `docker create --publish=<port>:6443` must bind 127.0.0.1 only."""
    import subprocess

    from kuberep.backends import kwok

    # the "real docker" is a stub that prints its arguments, one per line
    stub = tmp_path / "docker-stub"
    stub.write_text('#!/bin/sh\nprintf "%s\\n" "$@"\n')
    stub.chmod(0o755)
    monkeypatch.setattr(kwok.shutil, "which", lambda _: str(stub))
    shim = kwok.write_loopback_docker_shim(tmp_path / "bin")

    def run(*args: str) -> list[str]:
        return subprocess.run(["sh", str(shim), *args], capture_output=True, text=True, check=True).stdout.split()

    assert run("create", "--name=x", "--publish=40001:6443/tcp", "img") == [
        "create", "--name=x", "--publish=127.0.0.1:40001:6443/tcp", "img"]
    assert run("create", "--publish=127.0.0.1:5:6") == ["create", "--publish=127.0.0.1:5:6"]
    assert run("create", "--publish=[::1]:5:6") == ["create", "--publish=[::1]:5:6"]
    assert run("ps", "--publish=1:2") == ["ps", "--publish=1:2"]
