from __future__ import annotations

import hashlib
import logging
import time
from pathlib import Path
from urllib.parse import urlparse

from .. import tools
from ..config import Capability
from ..errors import CommandError, KubeREPError, SafetyError
from ..safety import api_servers, assert_local_cluster, default_kubeconfig_paths
from ..topology import kwok_nodes
from . import docker
from .base import Backend
from .hybrid import kwok_stage_files

log = logging.getLogger("kuberep.backends.kwok")

# kwokctl v0.8.0 default (docker runtime). Kept explicit so results record the exact version.
DEFAULT_KWOK_KUBE_VERSION = "v1.36.1"


def _digest(paths: list[Path]) -> dict[str, str | None]:
    return {str(p): hashlib.sha256(p.read_bytes()).hexdigest() if p.exists() else None for p in paths}


def normalize_version(v: str | None) -> str | None:
    """``1.36.1`` / ``v1.36.1`` -> ``v1.36.1``. Image references are not valid for kwok."""
    if not v:
        return None
    if "/" in v or ":" in v or "@" in v:
        raise SafetyError(f"kwok backend takes a Kubernetes version (e.g. v1.36.1), not an image: {v}")
    return v if v.startswith("v") else f"v{v}"


class KwokBackend(Backend):
    """Standalone kwokctl cluster: real apiserver/scheduler/controller-manager, virtual nodes only.

    By default kwokctl merges a context into $KUBECONFIG / ~/.kube/config and makes it current.
    KubeREP passes ``--kubeconfig <env>/kwok/kwokctl-kubeconfig.yaml`` (a private scratch file;
    ``--kubeconfig ""`` works for ``create`` but ``delete`` rejects it with "empty path") and sets
    KWOK_WORKDIR to the environment directory, then copies
    ``<workdir>/clusters/<name>/kubeconfig.yaml``. As a belt-and-braces check, every kwokctl call
    verifies the default kubeconfig files are byte-identical afterwards.

    Because KWOK_WORKDIR isolates kwokctl from other kwokctl clusters on the host, kwokctl's own
    port allocation cannot see their ports (it would happily pick a port another cluster already
    publishes, and the apiserver container then never starts). KubeREP therefore picks a free host
    port itself, passes ``--kube-apiserver-port`` and verifies afterwards that the kubeconfig points
    at a port published by *this* cluster's apiserver container.
    """

    NAME = "kwok"
    CAPABILITIES = frozenset(
        {
            Capability.VIRTUAL_NODES,
            Capability.POD_LIFECYCLE_SIMULATION,
            Capability.CONTROL_PLANE,
            Capability.STOP_START,
        }
    )
    REQUIRED_TOOLS = ("docker", "kwokctl", "kubectl")

    @property
    def _env(self) -> dict[str, str]:
        # kwokctl v0.8.0 has no --kube-version flag; the version selects the control-plane images
        # through KWOK_KUBE_VERSION (`${KWOK_KUBE_IMAGE_PREFIX}/kube-apiserver:${KWOK_KUBE_VERSION}`).
        return {"KWOK_WORKDIR": str(self.state.dir / "kwok"),
                "KWOK_KUBE_VERSION": self.effective_kubernetes_version()}

    @property
    def _short(self) -> str:
        return self.state.cluster_name

    @property
    def container_label(self) -> str:
        # kwokctl's docker runtime labels every container with the compose project name.
        return f"com.docker.compose.project=kwok-{self._short}"

    def default_kubernetes_version(self) -> str:
        return DEFAULT_KWOK_KUBE_VERSION

    def effective_kubernetes_version(self) -> str:
        return normalize_version(self.kubernetes_version) or DEFAULT_KWOK_KUBE_VERSION

    def _kwokctl(self, *args: str, timeout: float = 900, check: bool = True):
        before = _digest(default_kubeconfig_paths())
        proc = tools.run(["kwokctl", "--name", self._short, *args], env=self._env, timeout=timeout,
                         check=check)
        if _digest(default_kubeconfig_paths()) != before:
            raise SafetyError("kwokctl modified the default kubeconfig; aborting (please report this)")
        return proc

    @property
    def _scratch_kubeconfig(self) -> str:
        """Private file kwokctl may merge its context into (never a user kubeconfig)."""
        path = self.state.dir / "kwok" / "kwokctl-kubeconfig.yaml"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.touch(exist_ok=True)
        return str(path)

    def containers(self) -> list[str]:
        return docker.containers(self.container_label)

    def exists(self) -> bool:
        proc = tools.run(["kwokctl", "get", "clusters"], env=self._env, check=False, quiet=True)
        return self._short in proc.stdout.split()

    def create(self) -> None:
        if not self.exists():
            port = docker.free_host_port()
            # No --wait: kwokctl's wait exits 0 even after 5 minutes of a crash-looping apiserver.
            # KubeREP polls the apiserver itself and fails fast (wait_apiserver).
            args = ["create", "cluster", "--runtime", "docker",
                    "--kubeconfig", self._scratch_kubeconfig,
                    "--kube-apiserver-port", str(port)]
            for f in kwok_stage_files():
                args += ["--config", str(f)]
            self._kwokctl(*args)
        src = self.state.dir / "kwok" / "clusters" / self._short / "kubeconfig.yaml"
        if not src.exists():
            raise SafetyError("kwokctl did not produce a cluster kubeconfig in the KubeREP work directory")
        self.kubeconfig.write_text(src.read_text())
        assert_local_cluster(self.kubeconfig)
        self.wait_apiserver()
        self.assert_owns_api_port()

    def wait_apiserver(self, timeout: float = 300) -> float:
        """Wait until the apiserver answers; fail fast (with a diagnosis) if its container crash-loops."""
        from ..kube import Kube

        apiserver = f"kwok-{self._short}-kube-apiserver"
        start = time.monotonic()
        while True:
            proc = tools.run(["docker", "inspect", "--format", "{{.State.Status}} {{.RestartCount}}", apiserver],
                             check=False, quiet=True)
            status, _, restarts = proc.stdout.strip().partition(" ")
            if proc.returncode != 0 or status in ("exited", "dead") or int(restarts or 0) >= 3:
                self._fail_apiserver(apiserver, proc.stdout.strip() or "missing")
            if status == "running":
                try:
                    Kube(self.kubeconfig).server_version()
                    return time.monotonic() - start
                except Exception:  # noqa: BLE001 - not serving yet
                    pass
            if time.monotonic() - start > timeout:
                self._fail_apiserver(apiserver, f"not serving after {timeout:.0f}s ({status})")
            time.sleep(2)

    def _fail_apiserver(self, apiserver: str, status: str) -> None:
        logs = tools.run(["docker", "logs", "--tail", "5", apiserver], check=False, quiet=True)
        text = (logs.stderr or logs.stdout).strip()
        hint = "last log lines:\n" + text[-800:]
        if "is a directory" in text or "no such file" in text.lower():
            hint = (f"the KubeREP state directory ({self.state.dir.parent.name}/...) is not shared with the Docker "
                    "VM, so kwokctl's bind-mounted certificates appear empty inside the containers. Put "
                    "KUBEREP_HOME under a directory the VM mounts (Colima/Docker Desktop: your home directory). "
                    + hint)
        raise KubeREPError(f"kwok apiserver container {apiserver} is not healthy ({status})", hint=hint)

    def assert_owns_api_port(self) -> None:
        """The kubeconfig must point at the port published by this cluster's own apiserver."""
        apiserver = f"kwok-{self._short}-kube-apiserver"
        proc = tools.run(["docker", "port", apiserver, "6443/tcp"], check=False, quiet=True)
        published = {line.rsplit(":", 1)[-1].strip() for line in proc.stdout.splitlines() if ":" in line}
        for server in api_servers(self.kubeconfig):
            port = str(urlparse(server).port or "")
            if port not in published:
                raise SafetyError(
                    f"kubeconfig API port {port} is not published by {apiserver} (published: "
                    f"{sorted(published) or 'none'})",
                    hint="another cluster may own that port; `kuberep down` this environment and retry",
                )

    def apply_topology(self) -> None:
        self.kube().apply_objects(kwok_nodes(self.topology))

    def stop(self) -> None:
        self._kwokctl("stop", "cluster")

    def start(self) -> None:
        self._kwokctl("start", "cluster")
        self.assert_owns_api_port()

    def destroy(self) -> None:
        error: CommandError | None = None
        if self.exists():
            try:
                self._kwokctl("delete", "cluster", "--kubeconfig", self._scratch_kubeconfig)
            except CommandError as exc:
                error = exc
        # Partial creations (kwokctl killed mid-way, failed delete) can leave labelled containers
        # behind; remove exactly the containers labelled with this cluster's compose project.
        leftovers = self.containers()
        if leftovers:
            log.warning("removing %d leftover kwok containers of %s", len(leftovers), self._short)
            docker.remove_containers(leftovers)
        tools.run(["docker", "network", "rm", f"kwok-{self._short}"], check=False, quiet=True)
        if self.containers():
            raise error or SafetyError(f"could not remove all containers of {self._short}")

    def describe(self) -> dict:
        return {**super().describe(), "kubernetes_version": self.effective_kubernetes_version(),
                "containers_label": self.container_label}
