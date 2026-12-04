from __future__ import annotations

import os
from pathlib import Path

import yaml

from .. import tools
from ..config import Capability
from ..errors import CommandError, ConfigError
from ..safety import assert_local_cluster
from ..topology import kind_config, pool_labels, real_node_assignments
from .base import Backend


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

    def node_image(self) -> str | None:
        v = self.kubernetes_version
        if not v:
            return None
        return v if "/" in v or ":" in v else f"kindest/node:{v if v.startswith('v') else 'v' + v}"

    def exists(self) -> bool:
        proc = tools.run(["kind", "get", "clusters"], check=False, quiet=True)
        return self.state.cluster_name in proc.stdout.split()

    def create(self) -> None:
        cfg_path = self.state.dir / "kind-config.yaml"
        cfg_path.parent.mkdir(parents=True, exist_ok=True)
        cfg_path.write_text(yaml.safe_dump(kind_config(self.topology, self.node_image()), sort_keys=False))
        if not self.exists():
            tools.run(
                [
                    "kind",
                    "create",
                    "cluster",
                    "--name",
                    self.state.cluster_name,
                    "--config",
                    str(cfg_path),
                    "--kubeconfig",
                    str(self.kubeconfig),
                    "--wait",
                    "120s",
                ],
                timeout=900,
            )
        else:
            tools.run(
                ["kind", "export", "kubeconfig", "--name", self.state.cluster_name, "--kubeconfig",
                 str(self.kubeconfig)]
            )
        assert_local_cluster(self.kubeconfig)
        self.trust_extra_ca()

    def trust_extra_ca(self) -> None:
        """Opt-in: make node containerd trust an extra CA (e.g. a TLS-intercepting corporate proxy).

        Set KUBEREP_EXTRA_CA_FILE to a PEM file. Without it, nodes use only the kind image's CA bundle.
        """
        ca = os.environ.get("KUBEREP_EXTRA_CA_FILE")
        if not ca:
            return
        path = Path(ca).expanduser()
        if not path.is_file():
            raise ConfigError(f"KUBEREP_EXTRA_CA_FILE does not exist: {path.name}")
        for node in self._containers():
            tools.run(["docker", "cp", str(path), f"{node}:/usr/local/share/ca-certificates/kuberep-extra-ca.crt"])
            tools.run(["docker", "exec", node, "update-ca-certificates"])
            tools.run(["docker", "exec", node, "systemctl", "restart", "containerd"])

    def apply_topology(self) -> None:
        kube = self.kube()
        assignments = real_node_assignments(self.topology, self.state.cluster_name)
        cp = f"{self.state.cluster_name}-control-plane"
        expected = {cp, *assignments}

        def registered() -> bool:
            return expected <= {n.metadata.name for n in kube.nodes()}

        # Worker Node objects can appear a few seconds after `kind create` returns (observed with
        # kind v0.33 on a 3-node cluster), so labelling immediately fails with NotFound.
        kube.wait_for(f"{len(expected)} kind node(s) to register", registered, timeout=180, interval=1.0)
        kube.kubectl("label", "node", cp, "--overwrite", "kuberep.dev/node-kind=system",
                     "kuberep.dev/pool=system")
        for node, pool in assignments.items():
            labels = [f"{k}={v}" for k, v in pool_labels(pool).items()]
            kube.kubectl("label", "node", node, "--overwrite", *labels)
            for t in pool.taints:
                kube.kubectl("taint", "node", node, "--overwrite", f"{t.key}={t.value}:{t.effect}")

    def _containers(self) -> list[str]:
        proc = tools.run(
            ["docker", "ps", "-a", "--filter", f"label=io.x-k8s.kind.cluster={self.state.cluster_name}",
             "--format", "{{.Names}}"],
            quiet=True,
        )
        return [c for c in proc.stdout.split() if c.startswith(self.state.cluster_name)]

    def stop(self) -> None:
        names = self._containers()
        if names:
            tools.run(["docker", "stop", *names], timeout=300)

    def start(self) -> None:
        names = self._containers()
        if names:
            tools.run(["docker", "start", *names], timeout=300)
        # API server port is stable across restarts; refresh kubeconfig anyway.
        tools.run(["kind", "export", "kubeconfig", "--name", self.state.cluster_name, "--kubeconfig",
                   str(self.kubeconfig)])

    def destroy(self) -> None:
        if not self.exists():
            return
        try:
            tools.run(["kind", "delete", "cluster", "--name", self.state.cluster_name, "--kubeconfig",
                       str(self.kubeconfig)], timeout=600)
        except CommandError:
            if self.exists():
                raise

    def load_image(self, image: str) -> None:
        tools.run(["kind", "load", "docker-image", image, "--name", self.state.cluster_name], timeout=900)
