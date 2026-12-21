from __future__ import annotations

import logging
import os
from pathlib import Path

import yaml

from .. import tools
from ..config import Capability
from ..errors import CommandError, ConfigError, KubeREPError, PrerequisiteError
from ..safety import assert_local_cluster
from ..topology import NODE_KIND_LABEL, POOL_LABEL, kind_config, pool_labels
from . import docker
from .base import Backend

log = logging.getLogger("kuberep.backends.kind")

# Node images published with kind v0.33.0 (release notes). kind recommends pinning by digest
# because node images are built for a specific kind release.
KIND_NODE_IMAGES = {
    "v1.37.0": "kindest/node:v1.37.0@sha256:a1ed56cfb0e7b93589bdf97c8cd566405a265939e3620fc4f5de89adff580ae5",
    "v1.36.4": "kindest/node:v1.36.4@sha256:099e049362a1526b2db71494e1947aae99bd16290d7c895f2b7ea312e3cbfaed",
    "v1.35.8": "kindest/node:v1.35.8@sha256:07b2536e30b803ed61d1677a79df6115f798ce64c80f9e22f6ed45afd09323c0",
}
# v1.36 is inside Volcano's documented support range (<= 1.36) and Kueue's (>= 1.35);
# v1.37 (kind's own default) is not yet listed by Volcano.
DEFAULT_KUBERNETES_VERSION = "v1.36.4"

KNOWN_NODE_FAILURES = {
    "Too many open files": (
        "kind node could not start systemd: the container runtime VM ran out of inotify instances "
        "(fs.inotify.max_user_instances), usually because many kind clusters are running",
        "delete unused clusters, or raise the limit inside the Docker VM, e.g. `colima ssh -- sudo sysctl -w "
        "fs.inotify.max_user_instances=512 fs.inotify.max_user_watches=524288` (see docs/troubleshooting.md)",
    ),
    "x509: certificate signed by unknown authority": (
        "kind node cannot verify TLS certificates (TLS-intercepting proxy?)",
        "set KUBEREP_EXTRA_CA_FILE to your proxy CA bundle (see docs/troubleshooting.md)",
    ),
}


def node_image_for(version: str | None) -> str:
    """Resolve ``--kubernetes-version`` to a kind node image.

    ``None`` -> pinned default; ``1.36.4``/``v1.36.4`` -> digest-pinned image if known for this
    kind release, else ``kindest/node:<v>`` (unpinned); anything with ``/``, ``:`` or ``@`` is used
    verbatim as an image reference.
    """
    if not version:
        return KIND_NODE_IMAGES[DEFAULT_KUBERNETES_VERSION]
    if "/" in version or ":" in version or "@" in version:
        return version
    v = version if version.startswith("v") else f"v{version}"
    return KIND_NODE_IMAGES.get(v, f"kindest/node:{v}")


# kubeadm ClusterConfiguration sections per control-plane component.
KUBEADM_SECTIONS = {"kube-apiserver": "apiServer", "kube-controller-manager": "controllerManager",
                    "kube-scheduler": "scheduler"}


def kubeadm_arg_patches(args: dict[str, dict[str, str]]) -> dict:
    """kind config patches that add control-plane flags, for both kubeadm config versions.

    kind v0.33 writes kubeadm v1beta3 below Kubernetes 1.36 (extraArgs is a map: a merge patch adds
    keys) and v1beta4 from 1.36 (extraArgs is a list of name/value). kind ignores a patch whose
    apiVersion does not match, so both are emitted. In v1beta4 kind's own apiServer and
    controllerManager args are kept by appending; scheduler.extraArgs is empty in kind's template
    (no feature gates, IPv4), so it is set whole.
    """
    if not args:
        return {}
    v3: dict = {"apiVersion": "kubeadm.k8s.io/v1beta3", "kind": "ClusterConfiguration"}
    ops: list[dict] = []
    for comp, flags in sorted(args.items()):
        section = KUBEADM_SECTIONS[comp]
        v3[section] = {"extraArgs": dict(sorted(flags.items()))}
        items = [{"name": k, "value": v} for k, v in sorted(flags.items())]
        if comp == "kube-scheduler":
            ops.append({"op": "add", "path": f"/{section}/extraArgs", "value": items})
        else:
            ops += [{"op": "add", "path": f"/{section}/extraArgs/-", "value": it} for it in items]
    return {
        "kubeadmConfigPatches": [yaml.safe_dump(v3, sort_keys=False)],
        "kubeadmConfigPatchesJSON6902": [
            {"group": "kubeadm.k8s.io", "version": "v1beta4", "kind": "ClusterConfiguration",
             "patch": yaml.safe_dump(ops, sort_keys=False)},
        ],
    }


class KindBackend(Backend):
    """Real Kubernetes nodes as containers via kind (we do not reimplement provisioning)."""

    NAME = "kind"
    CAPABILITIES = frozenset(
        {
            Capability.REAL_CONTAINERS,
            Capability.REAL_NETWORK,
            Capability.CONTROL_PLANE,
            Capability.IMAGE_LOADING,
            Capability.STOP_START,
        }
    )
    REQUIRED_TOOLS = ("docker", "kind", "kubectl")

    @property
    def container_label(self) -> str:
        return f"io.x-k8s.kind.cluster={self.state.cluster_name}"

    def node_image(self) -> str:
        return node_image_for(self.kubernetes_version)

    def default_kubernetes_version(self) -> str:
        return DEFAULT_KUBERNETES_VERSION

    def cluster_config(self) -> dict:
        cfg = kind_config(self.topology, self.node_image())
        cfg.update(kubeadm_arg_patches(self.control_plane_args))
        return cfg

    def exists(self) -> bool:
        proc = tools.run(["kind", "get", "clusters"], check=False, quiet=True)
        return self.state.cluster_name in proc.stdout.split()

    def create(self) -> None:
        cfg_path = self.state.dir / "kind-config.yaml"
        cfg_path.parent.mkdir(parents=True, exist_ok=True)
        cfg_path.write_text(yaml.safe_dump(self.cluster_config(), sort_keys=False))
        if not self.exists():
            try:
                # --retain keeps failed nodes so their logs can be diagnosed; destroy() removes them.
                tools.run(["kind", "create", "cluster", "--name", self.state.cluster_name, "--config",
                           str(cfg_path), "--kubeconfig", str(self.kubeconfig), "--wait", "120s", "--retain"],
                          timeout=900)
            except CommandError as exc:
                self._diagnose_create_failure(exc)
                raise
        else:
            self.export_kubeconfig()
        assert_local_cluster(self.kubeconfig)
        self.trust_extra_ca()

    def _diagnose_create_failure(self, exc: CommandError) -> None:
        """Turn well-known node start-up failures into actionable errors (node logs are kept)."""
        logs = []
        for node in self._containers():
            proc = tools.run(["docker", "logs", "--tail", "60", node], check=False, quiet=True)
            logs.append(f"== {node}\n{proc.stdout}{proc.stderr}")
        text = "\n".join(logs)
        if text:
            (self.state.dir / "kind-node-logs.txt").write_text(tools.redact(text))
        for pattern, (msg, hint) in KNOWN_NODE_FAILURES.items():
            if pattern in text:
                raise PrerequisiteError(msg, hint=hint) from exc

    def export_kubeconfig(self) -> None:
        tools.run(["kind", "export", "kubeconfig", "--name", self.state.cluster_name, "--kubeconfig",
                   str(self.kubeconfig)])

    def trust_extra_ca(self) -> None:
        """Opt-in: make node containerd trust an extra CA (e.g. a TLS-intercepting proxy).

        Set KUBEREP_EXTRA_CA_FILE to a PEM file. Without it, nodes use only the kind image's CA bundle.
        """
        ca = os.environ.get("KUBEREP_EXTRA_CA_FILE")
        if not ca:
            return
        path = Path(ca).expanduser()
        if not path.is_file():
            raise ConfigError(f"KUBEREP_EXTRA_CA_FILE does not exist: {path.name}",
                              hint="unset it, or point it at a PEM bundle with your proxy's CA")
        for node in self._containers():
            tools.run(["docker", "cp", str(path), f"{node}:/usr/local/share/ca-certificates/kuberep-extra-ca.crt"])
            tools.run(["docker", "exec", node, "update-ca-certificates"])
            tools.run(["docker", "exec", node, "systemctl", "restart", "containerd"])

    def apply_topology(self) -> None:
        """Apply pool labels and taints to real nodes.

        Every kind node already carries ``kuberep.dev/pool`` from the kind config (set at node
        registration), so nodes are selected by pool label rather than by guessing kind's
        node-name ordering. Remaining labels (zone, gpu model, user labels) and taints are applied
        with kubectl, which also allows ``kubernetes.io``-prefixed keys that kubelets may not
        self-assign.
        """
        kube = self.kube()
        expected = sum(p.count for p in self.topology.real_pools) + 1  # real kind nodes only (hybrid)

        # Worker Node objects can appear a few seconds after `kind create` returns (observed with
        # kind v0.33 on a 3-node cluster), so wait for all of them before labelling.
        kube.wait_for(f"{expected} kind node(s) to register", lambda: len(kube.nodes()) >= expected,
                      timeout=180, interval=1.0)
        kube.kubectl("label", "nodes", "-l", f"{POOL_LABEL}=system", "--overwrite",
                     f"{NODE_KIND_LABEL}=system")
        for pool in self.topology.real_pools:
            sel = f"{POOL_LABEL}={pool.name}"
            found = kube.core.list_node(label_selector=sel).items
            if len(found) != pool.count:
                raise KubeREPError(f"expected {pool.count} kind node(s) in pool '{pool.name}', found {len(found)}")
            labels = [f"{k}={v}" for k, v in pool_labels(pool).items()]
            kube.kubectl("label", "nodes", "-l", sel, "--overwrite", *labels)
            for t in pool.taints:
                kube.kubectl("taint", "nodes", "-l", sel, "--overwrite", f"{t.key}={t.value}:{t.effect}")

    def wait_ready(self, timeout: float = 300) -> float:
        kube = self.kube()
        expected = self.topology.total() + 1
        return kube.wait_for(f"{expected} Ready nodes", lambda: kube.nodes_ready(expected), timeout)

    def _containers(self) -> list[str]:
        return [c for c in docker.containers(self.container_label) if c.startswith(self.state.cluster_name)]

    def containers(self) -> list[str]:
        return self._containers()

    def stop(self) -> None:
        names = self._containers()
        if names:
            tools.run(["docker", "stop", *names], timeout=300)

    def start(self) -> None:
        names = self._containers()
        if names:
            tools.run(["docker", "start", *names], timeout=300)
        # The API server host port is fixed at creation; refresh the kubeconfig anyway.
        self.export_kubeconfig()
        assert_local_cluster(self.kubeconfig)

    def destroy(self) -> None:
        error: CommandError | None = None
        if self.exists():
            try:
                tools.run(["kind", "delete", "cluster", "--name", self.state.cluster_name, "--kubeconfig",
                           str(self.kubeconfig)], timeout=600)
            except CommandError as exc:
                error = exc
        # Fallback for partial creations / failed deletes: remove exactly the containers carrying
        # this cluster's kind label.
        leftovers = self._containers()
        if leftovers:
            log.warning("removing %d leftover kind containers of %s", len(leftovers), self.state.cluster_name)
            docker.remove_containers(leftovers)
        if self._containers() or (error is not None and self.exists()):
            raise error or KubeREPError(f"could not remove all containers of {self.state.cluster_name}")

    def load_image(self, image: str) -> None:
        tools.run(["kind", "load", "docker-image", image, "--name", self.state.cluster_name], timeout=900)

    def describe(self) -> dict:
        return {**super().describe(), "node_image": self.node_image(), "containers_label": self.container_label}
