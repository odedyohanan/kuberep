from __future__ import annotations

from ..config import Capability
from ..errors import SafetyError
from .base import Backend


class ExistingBackend(Backend):
    """Use a cluster KubeREP did not create. Opt-in only; never created or destroyed by KubeREP.

    The user must register it explicitly (``kuberep up PROFILE --kubeconfig FILE --allow-existing``).
    KubeREP copies the kubeconfig into the environment directory, so later commands never fall
    back to the default context. Capabilities are assumed to be those of a real cluster; virtual
    nodes are only available if a KWOK controller is already installed there.
    """

    NAME = "existing"
    CAPABILITIES = frozenset({Capability.REAL_CONTAINERS, Capability.REAL_NETWORK, Capability.CONTROL_PLANE})
    REQUIRED_TOOLS = ("kubectl",)

    def exists(self) -> bool:
        return self.kubeconfig.exists()

    def create(self) -> None:
        if not self.kubeconfig.exists():
            raise SafetyError("existing backend requires an explicitly registered kubeconfig")

    def apply_topology(self) -> None:
        if self.topology.total():
            raise SafetyError("KubeREP does not modify node topology of clusters it does not own")

    def wait_ready(self, timeout: float = 300) -> float:
        kube = self.kube()
        return kube.wait_for("API server", lambda: bool(kube.server_version()), timeout)

    def destroy(self) -> None:
        """Never destroys an existing cluster; only forgets the registration."""
