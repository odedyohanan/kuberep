from __future__ import annotations

import logging
from pathlib import Path

import yaml

from .. import tools
from ..config import Capability
from ..errors import ConfigError, SafetyError
from .base import Backend

log = logging.getLogger("kuberep.backends.existing")


class ExistingBackend(Backend):
    """Use a cluster KubeREP did not create. Opt-in only; never created or destroyed by KubeREP.

    The user must register it explicitly (``kuberep up PROFILE --kubeconfig FILE --allow-existing``).
    KubeREP stores a *minified* copy (current context only, credentials flattened) in the
    environment directory, so later commands never fall back to the default kubeconfig and other
    contexts of the source file are never visible to KubeREP. Capabilities are assumed to be those
    of a real cluster; virtual nodes are only available if a KWOK controller is already installed.
    """

    NAME = "existing"
    CAPABILITIES = frozenset({Capability.REAL_CONTAINERS, Capability.REAL_NETWORK, Capability.CONTROL_PLANE})
    REQUIRED_TOOLS = ("kubectl",)

    def register(self, source: str | Path, context: str | None = None) -> None:
        """Copy only ``context`` (default: the source's current context) into the env kubeconfig."""
        src = Path(source).expanduser()
        if not src.is_file():
            raise ConfigError(f"kubeconfig not found: {src.name}")
        args = ["kubectl", "config", "view", "--kubeconfig", str(src), "--minify", "--flatten", "--raw"]
        if context:
            args += ["--context", context]
        proc = tools.run(args, check=False, quiet=True)
        data = yaml.safe_load(proc.stdout or "") if proc.returncode == 0 else None
        if not data or not data.get("clusters"):
            raise ConfigError(f"kubeconfig {src.name} has no usable current context",
                              hint="pass a kubeconfig whose current-context points at the cluster to use")
        self.kubeconfig.parent.mkdir(parents=True, exist_ok=True)
        self.kubeconfig.write_text(yaml.safe_dump(data, sort_keys=False))
        self.kubeconfig.chmod(0o600)

    def exists(self) -> bool:
        return self.kubeconfig.exists()

    def create(self) -> None:
        if not self.kubeconfig.exists():
            raise SafetyError("existing backend requires an explicitly registered kubeconfig")
        if self.control_plane_args:
            log.warning("ignoring control_plane_args: KubeREP does not reconfigure clusters it does not own")

    def apply_topology(self) -> None:
        if self.topology.total():
            raise SafetyError("KubeREP does not modify node topology of clusters it does not own")

    def wait_ready(self, timeout: float = 300) -> float:
        kube = self.kube()
        return kube.wait_for("API server", lambda: bool(kube.server_version()), timeout)

    def stop(self) -> None:
        raise SafetyError("KubeREP never stops clusters it does not own")

    def start(self) -> None:
        raise SafetyError("KubeREP never starts clusters it does not own")

    def destroy(self) -> None:
        """Never destroys an existing cluster; only forgets the registration."""
