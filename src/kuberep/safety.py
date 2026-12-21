"""Environment safety guards.

Rules enforced here (see docs/architecture/safety.md):
  * KubeREP only talks to clusters through an isolated kubeconfig it created (or one the user
    explicitly registered with `--allow-existing`).
  * Managed environments must point at a loopback API server (kind / kwokctl expose the API on
    127.0.0.1). Anything else is refused.
  * Every object KubeREP creates carries OWNED_LABEL; cleanup only deletes labelled objects or
    namespaces KubeREP created.
"""

from __future__ import annotations

import ipaddress
import os
from pathlib import Path
from urllib.parse import urlparse

import yaml

from .errors import SafetyError

OWNED_LABEL_KEY = "kuberep.dev/owned-by"
OWNED_LABEL_VALUE = "kuberep"
OWNED_LABELS = {OWNED_LABEL_KEY: OWNED_LABEL_VALUE}
EXPERIMENT_LABEL = "kuberep.dev/experiment"
RUN_LABEL = "kuberep.dev/run"
WORKLOAD_NAMESPACE = "kuberep-workloads"
OWNED_SELECTOR = f"{OWNED_LABEL_KEY}={OWNED_LABEL_VALUE}"
COMPONENT_LABEL = "kuberep.dev/component"  # set on objects of components deployed with `kuberep deploy`
# Experiment state = owned objects that do not belong to a deployed component. reset/teardown use this
# so they never delete a deployed operator's PriorityClasses, Jobs, etc.
EXPERIMENT_SELECTOR = f"{OWNED_SELECTOR},!{COMPONENT_LABEL}"


def default_kubeconfig_paths() -> list[Path]:
    """The user's kubeconfigs: ~/.kube/config and every $KUBECONFIG entry, except KubeREP's own.

    An agent often exports ``KUBECONFIG=$(kuberep kubeconfig -e ENV)``; that file lives under
    ``$KUBEREP_HOME/envs`` and is the environment's isolated kubeconfig, not the user's default.
    """
    from .state import envs_dir

    own = envs_dir().expanduser().resolve()
    paths = [Path.home() / ".kube" / "config"]
    env = os.environ.get("KUBECONFIG")
    if env:
        for entry in env.split(os.pathsep):
            if entry and not Path(entry).expanduser().resolve().is_relative_to(own):
                paths.append(Path(entry))
    return [p.expanduser().resolve() for p in paths]


def assert_isolated_kubeconfig(path: str | Path) -> None:
    """Refuse to operate on the user's default kubeconfig files."""
    p = Path(path).expanduser().resolve()
    if p in default_kubeconfig_paths():
        raise SafetyError(
            f"refusing to use the default kubeconfig ({p.name}) for a managed environment",
            hint="KubeREP keeps a separate kubeconfig per environment under KUBEREP_HOME",
        )


def _is_loopback(host: str) -> bool:
    if host in ("localhost",):
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def api_servers(kubeconfig: str | Path) -> list[str]:
    data = yaml.safe_load(Path(kubeconfig).read_text()) or {}
    return [c.get("cluster", {}).get("server", "") for c in data.get("clusters", [])]


def assert_local_cluster(kubeconfig: str | Path) -> None:
    """Managed environments must only reference loopback API servers."""
    servers = api_servers(kubeconfig)
    if not servers:
        raise SafetyError(f"kubeconfig {Path(kubeconfig).name} has no clusters")
    for server in servers:
        host = urlparse(server).hostname or ""
        if not _is_loopback(host):
            raise SafetyError(
                f"kubeconfig points at non-local API server '{server}'",
                hint="managed KubeREP environments only use local kind/kwok clusters; "
                "use the 'existing' backend with --allow-existing for other clusters",
            )


def assert_owned(labels: dict[str, str] | None, what: str) -> None:
    if (labels or {}).get(OWNED_LABEL_KEY) != OWNED_LABEL_VALUE:
        raise SafetyError(f"refusing to modify {what}: not labelled {OWNED_SELECTOR}")
