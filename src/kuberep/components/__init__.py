"""Infrastructure component lifecycle driven by catalog entries.

Install uses upstream mechanisms (pinned Helm charts or pinned release manifests). Readiness is
*not* "helm install succeeded": we wait for deployments to be available, CRDs to be established,
webhook services to have endpoints, and then run a component-specific functional check that
exercises the component through the Kubernetes API.
"""

from __future__ import annotations

import hashlib
import logging
import time
from collections.abc import Callable
from dataclasses import dataclass, field

from kubernetes.client.rest import ApiException

from .. import tools
from ..config import Capability, Component
from ..errors import CapabilityError, ComponentError, ConfigError
from ..kube import Kube

log = logging.getLogger("kuberep.components")

FunctionalCheck = Callable[[Kube, Component], str]
CHECKS: dict[str, FunctionalCheck] = {}


def functional_check(name: str) -> Callable[[FunctionalCheck], FunctionalCheck]:
    def deco(fn: FunctionalCheck) -> FunctionalCheck:
        CHECKS[name] = fn
        return fn

    return deco


@dataclass
class ComponentReport:
    name: str
    version: str
    install_seconds: float = 0.0
    ready_seconds: float = 0.0
    functional: str = "not-run"
    effective_values: dict = field(default_factory=dict)


def order_components(names: list[str], catalog) -> list[str]:  # noqa: ANN001
    """Topologically order by depends_on; reject conflicts."""
    seen: list[str] = []

    def visit(n: str, stack: tuple[str, ...]) -> None:
        if n in stack:
            raise ConfigError(f"component dependency cycle: {' -> '.join(stack + (n,))}")
        if n in seen:
            return
        comp = catalog.component(n)
        for d in comp.spec.depends_on:
            visit(d, stack + (n,))
        seen.append(n)

    for n in names:
        visit(n, ())
    for n in seen:
        for c in catalog.component(n).spec.conflicts:
            if c in seen:
                raise ConfigError(f"components '{n}' and '{c}' conflict and cannot be installed together")
    return seen


def check_capabilities(comp: Component, caps: set[Capability]) -> None:
    missing = set(comp.spec.requires_capabilities) - caps
    if missing:
        raise CapabilityError(
            f"component '{comp.metadata.name}' requires {sorted(m.value for m in missing)}",
            hint="choose a profile/backend that provides them (e.g. 'hybrid' for real system pods + KWOK)",
        )


def fetch_verified(url: str, sha256: str | None) -> str:
    """Download a manifest once into KUBEREP_HOME/cache/manifests and verify its sha256 before use.

    Returns a local path. Without a pinned checksum the URL is applied directly (logged). curl is used
    so the system trust store applies (TLS-intercepting proxies work as for kubectl/helm)."""
    if not sha256:
        log.warning("manifest %s has no pinned sha256; applying unverified", url)
        return url
    from ..state import home

    dest = home() / "cache" / "manifests" / f"{sha256}.yaml"
    if not dest.exists():
        dest.parent.mkdir(parents=True, exist_ok=True)
        tmp = dest.with_suffix(".tmp")
        tools.run(["curl", "-fsSL", "--max-filesize", str(50 * 2**20), "-o", str(tmp), url], timeout=300)
        got = hashlib.sha256(tmp.read_bytes()).hexdigest()
        if got != sha256:
            tmp.unlink(missing_ok=True)
            raise ComponentError(f"checksum mismatch for {url}: expected {sha256}, got {got}",
                                 hint="the upstream asset changed; verify it and update the catalog entry")
        tmp.replace(dest)
    return str(dest)


def install(kube: Kube, comp: Component) -> ComponentReport:
    spec = comp.spec
    rep = ComponentReport(comp.metadata.name, spec.version, effective_values=spec.install.values)
    t0 = time.monotonic()
    inst = spec.install
    if inst.type == "helm":
        if not (inst.chart and inst.version):
            raise ConfigError(f"component {comp.metadata.name}: helm install needs chart and version")
        release = inst.release or comp.metadata.name
        args = ["upgrade", "--install", release, inst.chart, "--version", inst.version,
                "--namespace", spec.namespace or "default", "--create-namespace", "--wait",
                "--timeout", f"{inst.timeout}s"]
        if inst.repo:
            args += ["--repo", inst.repo]
        import tempfile

        import yaml

        with tempfile.NamedTemporaryFile("w", suffix=".yaml", delete=False) as fh:
            yaml.safe_dump(inst.values, fh)
        args += ["-f", fh.name]
        kube.helm(*args, timeout=inst.timeout + 120)
    elif inst.type == "manifest":
        for i, url in enumerate(inst.urls):
            kube.apply_file(fetch_verified(url, inst.sha256[i] if i < len(inst.sha256) else None),
                            server_side=inst.server_side)
    elif inst.type == "builtin":
        pass
    rep.install_seconds = round(time.monotonic() - t0, 2)
    rep.ready_seconds = round(wait_ready(kube, comp), 2)
    rep.functional = verify(kube, comp)
    return rep


def wait_ready(kube: Kube, comp: Component) -> float:
    r = comp.spec.readiness
    ns = comp.spec.namespace or "default"
    t0 = time.monotonic()
    for crd in r.crds:
        kube.wait_for(f"CRD {crd}", lambda c=crd: kube.crd_exists(c), r.timeout)
    for dep in r.deployments:
        kube.wait_for(f"deployment {ns}/{dep}", lambda d=dep: kube.deployment_ready(ns, d), r.timeout)
    for svc in r.webhooks:
        kube.wait_for(f"webhook service {ns}/{svc} endpoints",
                      lambda s=svc: kube.service_has_endpoints(ns, s), r.timeout)
    return time.monotonic() - t0


def verify(kube: Kube, comp: Component, attempts: int = 10) -> str:
    name = comp.spec.functional_check
    if not name:
        return "none-defined"
    from . import checks  # noqa: F401  (registers checks)

    fn = CHECKS.get(name)
    if fn is None:
        raise ComponentError(f"component {comp.metadata.name}: unknown functional check '{name}'")
    last: Exception | None = None
    for i in range(attempts):
        try:
            return fn(kube, comp)
        except (ApiException, ComponentError) as exc:  # webhooks often need a few seconds
            last = exc
            time.sleep(min(2 + i * 2, 10))
    raise ComponentError(f"functional check '{name}' failed for {comp.metadata.name}: {last}")


def is_installed(kube: Kube, comp: Component) -> bool:
    r = comp.spec.readiness
    ns = comp.spec.namespace or "default"
    try:
        if any(not kube.crd_exists(c) for c in r.crds):
            return False
        return all(kube.deployment_ready(ns, d) for d in r.deployments) and bool(r.crds or r.deployments)
    except ApiException:
        return False


def detect_present(kube: Kube, comp: Component) -> list[str]:
    """Evidence that (parts of) a component already exist in the cluster, e.g. installed by the user.

    Used before installing so KubeREP never upgrades/overwrites a release or CRD set it does not own.
    """
    spec = comp.spec
    found: list[str] = []
    ns = spec.namespace or "default"
    if spec.install.type == "helm":
        release = spec.install.release or comp.metadata.name
        proc = kube.helm("list", "-A", "-q", "--filter", f"^{release}$")
        if release in proc.stdout.split():
            found.append(f"helm release {release}")
    try:
        found += [f"CRD {c}" for c in spec.readiness.crds if kube.crd_exists(c)]
        for d in spec.readiness.deployments:
            try:
                kube.apps.read_namespaced_deployment(d, ns)
                found.append(f"deployment {ns}/{d}")
            except ApiException as exc:
                if exc.status != 404:
                    raise
    except ApiException as exc:
        found.append(f"unable to inspect cluster ({exc.status})")
    return found


def uninstall(kube: Kube, comp: Component, *, foreign_cluster: bool = False) -> None:
    """Remove a component and its cluster-scoped leftovers (webhooks first, so deletes don't hang).

    ``foreign_cluster=True`` (the 'existing' backend) removes only the Helm release KubeREP
    installed: no CRDs (deleting a CRD cascades to every custom resource of that type,
    cluster-wide), no namespaces, no extra cluster-scoped objects; manifest components are refused.
    """
    spec = comp.spec
    u = spec.uninstall
    if foreign_cluster:
        if spec.install.type != "helm":
            from ..errors import SafetyError

            raise SafetyError(f"refusing to delete manifest component {comp.metadata.name} from a cluster "
                              "KubeREP does not own", hint="remove it manually if you really want to")
        release = spec.install.release or comp.metadata.name
        proc = kube.helm("list", "-n", spec.namespace or "default", "-q")
        if release in proc.stdout.split():
            kube.helm("uninstall", release, "-n", spec.namespace or "default", "--wait", "--timeout", "300s")
        return
    for wh in u.webhook_configurations:
        kind = "validatingwebhookconfiguration" if wh.startswith("validating:") else "mutatingwebhookconfiguration"
        kube.kubectl("delete", kind, wh.split(":", 1)[1], "--ignore-not-found", "--wait=false", check=False)
    if spec.install.type == "helm":
        proc = kube.helm("list", "-n", spec.namespace or "default", "-q")
        release = spec.install.release or comp.metadata.name
        if release in proc.stdout.split():
            kube.helm("uninstall", release, "-n", spec.namespace or "default", "--wait", "--timeout", "300s")
    elif spec.install.type == "manifest":
        for url in reversed(spec.install.urls):
            kube.kubectl("delete", "-f", url, "--ignore-not-found", "--wait=false", check=False, timeout=300)
    for item in u.cluster_scoped:
        kind, _, name = item.partition("/")
        kube.kubectl("delete", kind, name, "--ignore-not-found", "--wait=false", check=False)
    crds = list(u.crds)
    if u.crd_groups:
        proc = kube.kubectl("get", "crd", "-o", "name", check=False)
        for line in proc.stdout.split():
            n = line.split("/", 1)[-1]
            if any(n.endswith("." + g) for g in u.crd_groups):
                crds.append(n)
    for crd in crds:
        kube.kubectl("delete", "crd", crd, "--ignore-not-found", "--timeout=120s", check=False, timeout=180)
    for ns in u.namespaces:
        kube.kubectl("delete", "ns", ns, "--ignore-not-found", "--timeout=180s", check=False, timeout=240)
