"""Shared helpers for the infrastructure unit tests (no cluster, no docker needed).

Every test that touches state runs with a throwaway HOME, KUBECONFIG and KUBEREP_HOME, so the
developer's real kubeconfig is never read or written.
"""

from __future__ import annotations

import hashlib
from pathlib import Path

import pytest

FIXTURE_CATALOG = Path(__file__).resolve().parent.parent / "fixtures" / "infra-catalog"

FAKE_REMOTE_KUBECONFIG = """apiVersion: v1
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


def local_kubeconfig(port: int = 6443, host: str = "127.0.0.1", extra_remote: bool = False) -> str:
    clusters = [f'- name: local\n  cluster: {{server: "https://{host}:{port}"}}']
    contexts = ["- name: local\n  context: {cluster: local, user: u}"]
    if extra_remote:
        clusters.append('- name: prod-remote\n  cluster: {server: "https://prod.example.invalid:6443"}')
        contexts.append("- name: prod\n  context: {cluster: prod-remote, user: u}")
    return ("apiVersion: v1\nkind: Config\nclusters:\n" + "\n".join(clusters) + "\ncontexts:\n"
            + "\n".join(contexts) + "\ncurrent-context: local\nusers:\n- name: u\n  user: {token: t}\n")


def sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


@pytest.fixture
def isolated_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Fake HOME with a fake remote default kubeconfig, fake KUBECONFIG, temp KUBEREP_HOME."""
    home = tmp_path / "home"
    (home / ".kube").mkdir(parents=True)
    (home / ".kube" / "config").write_text(FAKE_REMOTE_KUBECONFIG)
    alt = home / ".kube" / "alt-config"
    alt.write_text(FAKE_REMOTE_KUBECONFIG)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("KUBECONFIG", str(alt))
    monkeypatch.setenv("KUBEREP_HOME", str(tmp_path / "kuberep-home"))
    monkeypatch.delenv("KUBEREP_ENV", raising=False)
    monkeypatch.setenv("KUBEREP_CATALOG_PATH", str(FIXTURE_CATALOG))
    return home
