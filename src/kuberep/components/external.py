"""External components: services that run next to the cluster (Docker Compose), not inside it.

A component with ``install: {type: external, handler: NAME}`` is driven by the handler registered
under NAME. Handlers get the ``Lab`` so they can see the backend, its containers and the env dir.
Everything an external component creates is a Compose project named ``kuberep-<env>-<component>``,
removed with the environment.

Built-in handler: ``observability`` (Prometheus + Grafana scraping the cluster's control plane).
"""

from __future__ import annotations

import base64
import json
import logging
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol

import yaml

from .. import tools
from ..backends.hybrid import KWOK_METRICS_NODEPORT, KWOK_METRICS_SERVICE
from ..config import Component
from ..errors import ComponentError, ConfigError

if TYPE_CHECKING:  # pragma: no cover
    from ..lab import Lab

log = logging.getLogger("kuberep.components.external")


class ExternalHandler(Protocol):
    def install(self, lab: Lab, comp: Component) -> dict[str, str]:
        """Create and start the service; return its endpoints ({name: url})."""

    def uninstall(self, lab: Lab, comp: Component) -> None: ...

    def stop(self, lab: Lab, comp: Component) -> None: ...

    def start(self, lab: Lab, comp: Component) -> None: ...

    def check(self, lab: Lab, comp: Component, *, functional: bool) -> str:
        """Raise ComponentError if not usable now; return a short detail otherwise."""


HANDLERS: dict[str, ExternalHandler] = {}


def register_handler(name: str):  # noqa: ANN201
    def deco(cls: type) -> type:
        HANDLERS[name] = cls()
        return cls

    return deco


def handler_for(comp: Component) -> ExternalHandler:
    name = comp.spec.install.handler
    if not name or name not in HANDLERS:
        raise ConfigError(f"component {comp.metadata.name}: unknown external handler '{name}'",
                          hint=f"available: {', '.join(sorted(HANDLERS)) or '(none)'}")
    return HANDLERS[name]


def is_external(comp: Component) -> bool:
    return comp.spec.install.type == "external"


def project_name(lab: Lab, comp: Component) -> str:
    return f"kuberep-{lab.name}-{comp.metadata.name}"


# ------------------------------------------------------------------ helpers


def compose(project: str, workdir: Path, *args: str, timeout: float = 600, check: bool = True):  # noqa: ANN201
    return tools.run(["docker", "compose", "-p", project, "--project-directory", str(workdir),
                      "-f", str(workdir / "compose.yaml"), *args], timeout=timeout, check=check)


def http_get(url: str, timeout: float = 5) -> tuple[int, str]:
    if not url.startswith("http://127.0.0.1:"):  # loopback only: never reach out from here
        raise ConfigError(f"refusing non-loopback URL {url}")
    try:
        with urllib.request.urlopen(url, timeout=timeout) as resp:  # noqa: S310 - loopback only, checked above
            return resp.status, resp.read().decode(errors="replace")
    except urllib.error.HTTPError as exc:
        return exc.code, ""
    except (urllib.error.URLError, OSError) as exc:
        return 0, str(exc)


def wait_http(url: str, timeout: float) -> None:
    deadline = time.monotonic() + timeout
    status, body = 0, ""
    while time.monotonic() < deadline:
        status, body = http_get(url)
        if status == 200:
            return
        time.sleep(1)
    raise ComponentError(f"{url} not ready after {timeout:.0f}s (last status {status}: {body[:120]})")


def cluster_credentials(kubeconfig: Path, out: Path) -> None:
    """Write the cluster CA and admin client certificate from a kubeconfig as PEM files."""
    cfg = yaml.safe_load(kubeconfig.read_text())
    cluster = cfg["clusters"][0]["cluster"]
    user = cfg["users"][0]["user"]
    base = kubeconfig.parent

    def pem(data_key: str, file_key: str, src: dict[str, Any]) -> bytes:
        if src.get(data_key):
            return base64.b64decode(src[data_key])
        if src.get(file_key):
            p = Path(src[file_key])
            return (p if p.is_absolute() else base / p).read_bytes()
        raise ConfigError(f"kubeconfig has no {data_key} or {file_key}: cannot give Prometheus credentials")

    out.mkdir(parents=True, exist_ok=True)
    for name, data in (("ca.crt", pem("certificate-authority-data", "certificate-authority", cluster)),
                       ("client.crt", pem("client-certificate-data", "client-certificate", user)),
                       ("client.key", pem("client-key-data", "client-key", user))):
        f = out / name
        f.write_bytes(data)
        f.chmod(0o644)  # read by the container's non-root user; the env dir itself is owner-only


def container_network(container: str) -> str:
    proc = tools.run(["docker", "inspect", "-f", "{{json .NetworkSettings.Networks}}", container], timeout=30)
    nets = list((json.loads(proc.stdout.strip() or "{}") or {}).keys())
    if not nets:
        raise ComponentError(f"container {container} is not on any docker network")
    return nets[0]


# ------------------------------------------------------------------ observability


def scrape_targets(backend: str, containers: list[str]) -> tuple[str, list[dict[str, Any]]]:
    """(apiserver container, scrape jobs) for the cluster's control-plane containers."""
    tls_ca = {"ca_file": "/kuberep/certs/ca.crt", "cert_file": "/kuberep/certs/client.crt",
              "key_file": "/kuberep/certs/client.key"}
    if backend == "kwok":
        by_role = {role: next((c for c in containers if c.endswith(role)), None)
                   for role in ("kube-apiserver", "kube-scheduler", "kube-controller-manager", "kwok-controller")}
        api = by_role["kube-apiserver"]
    elif backend in ("kind", "hybrid"):
        api = next((c for c in containers if c.endswith("-control-plane")), None)
        by_role = {}
    else:
        raise ConfigError(f"observability is not supported on backend '{backend}'",
                          hint="use a kwok, kind or hybrid environment")
    if not api:
        raise ComponentError("cannot find the cluster's API server container")
    jobs: list[dict[str, Any]] = [
        {"job_name": "prometheus", "static_configs": [{"targets": ["localhost:9090"]}]},
        {"job_name": "kube-apiserver", "scheme": "https",
         "tls_config": {**tls_ca, "server_name": "localhost"},
         "static_configs": [{"targets": [f"{api}:6443"]}]},
    ]
    # The scheduler and controller-manager serve self-signed certificates generated at startup.
    self_signed = {**tls_ca, "insecure_skip_verify": True}
    if by_role.get("kube-scheduler"):
        jobs.append({"job_name": "kube-scheduler", "scheme": "https", "tls_config": self_signed,
                     "static_configs": [{"targets": [f"{by_role['kube-scheduler']}:10259"]}]})
    if by_role.get("kube-controller-manager"):
        jobs.append({"job_name": "kube-controller-manager", "scheme": "https", "tls_config": self_signed,
                     "static_configs": [{"targets": [f"{by_role['kube-controller-manager']}:10257"]}]})
    kwok = None
    if by_role.get("kwok-controller"):
        kwok = f"{by_role['kwok-controller']}:10247"
    elif backend == "hybrid":
        # kwok-controller is a pod; the kind node forwards its fixed NodePort to it.
        kwok = f"{api}:{KWOK_METRICS_NODEPORT}"
    if kwok:
        jobs.append({"job_name": "kwok-controller", "static_configs": [{"targets": [kwok]}]})
        # Synthetic usage gauges (catalog/kwok/metrics.yaml): one target per node from KWOK's discovery.
        # Discovery reports kwok-controller's own address (a pod IP on hybrid), so it is rewritten.
        jobs.append({"job_name": "kwok-usage",
                     "http_sd_configs": [{"url": f"http://{kwok}/discovery/prometheus", "refresh_interval": "15s"}],
                     "relabel_configs": [{"source_labels": ["__metrics_path__"],
                                          "regex": "/metrics/nodes/[^/]+/metrics/kuberep", "action": "keep"},
                                         {"target_label": "__address__", "replacement": kwok}]})
    return api, jobs


def _image(comp: Component, prefix: str) -> str:
    img = next((i for i in comp.spec.images if i.split("/")[-1].startswith(prefix + ":")), None)
    if not img:
        raise ConfigError(f"component {comp.metadata.name}: no pinned {prefix} image in spec.images")
    return img


def render_observability(lab: Lab, comp: Component, workdir: Path, network: str,
                         jobs: list[dict[str, Any]]) -> None:
    (workdir / "prometheus").mkdir(parents=True, exist_ok=True)
    (workdir / "grafana" / "datasources").mkdir(parents=True, exist_ok=True)
    prom = {"global": {"scrape_interval": "5s", "scrape_timeout": "4s", "evaluation_interval": "5s",
                       "external_labels": {"kuberep_env": lab.name, "kuberep_backend": lab.backend_name}},
            "scrape_configs": jobs}
    (workdir / "prometheus" / "prometheus.yaml").write_text(
        "# Generated by KubeREP for environment " + lab.name + "; rewritten on install.\n"
        + yaml.safe_dump(prom, sort_keys=False))
    ds = {"apiVersion": 1, "datasources": [{"name": "Prometheus", "uid": "prometheus", "type": "prometheus",
                                            "access": "proxy", "url": "http://prometheus:9090",
                                            "isDefault": True, "jsonData": {"timeInterval": "5s"}}]}
    (workdir / "grafana" / "datasources" / "prometheus.yaml").write_text(yaml.safe_dump(ds, sort_keys=False))
    labels = {"kuberep.dev/env": lab.name, "kuberep.dev/uid": lab.state.uid,
              "kuberep.dev/component": comp.metadata.name}
    compose_doc = {
        "services": {
            "prometheus": {
                "image": _image(comp, "prometheus"),
                "command": ["--config.file=/etc/prometheus/prometheus.yaml", "--storage.tsdb.path=/prometheus",
                            "--storage.tsdb.retention.time=7d", "--web.enable-lifecycle"],
                "ports": ["127.0.0.1::9090"],  # loopback only, a free host port
                "volumes": ["./prometheus:/etc/prometheus:ro", "./certs:/kuberep/certs:ro",
                            "prometheus-data:/prometheus"],
                "labels": labels, "networks": ["default", "cluster"],
            },
            "grafana": {
                "image": _image(comp, "grafana"),
                "environment": {  # local, single-user: anonymous admin, reachable on loopback only
                    "GF_AUTH_ANONYMOUS_ENABLED": "true", "GF_AUTH_ANONYMOUS_ORG_ROLE": "Admin",
                    "GF_AUTH_DISABLE_LOGIN_FORM": "true", "GF_ANALYTICS_REPORTING_ENABLED": "false",
                    "GF_ANALYTICS_CHECK_FOR_UPDATES": "false", "GF_NEWS_NEWS_FEED_ENABLED": "false"},
                "ports": ["127.0.0.1::3000"],
                "volumes": ["./grafana:/etc/grafana/provisioning:ro", "grafana-data:/var/lib/grafana"],
                "labels": labels, "depends_on": ["prometheus"],
            },
        },
        "networks": {"cluster": {"external": True, "name": network}},
        "volumes": {"prometheus-data": {}, "grafana-data": {}},
    }
    (workdir / "compose.yaml").write_text(
        "# Generated by KubeREP; managed with `docker compose -p " + project_name(lab, comp) + "`.\n"
        + yaml.safe_dump(compose_doc, sort_keys=False))


def _port(project: str, workdir: Path, service: str, port: int) -> str:
    out = compose(project, workdir, "port", service, str(port), timeout=60).stdout.strip()
    host, _, p = out.rpartition(":")
    if not p.isdigit():
        raise ComponentError(f"cannot find the host port of {service}: {out!r}")
    return f"http://127.0.0.1:{p}"


@register_handler("observability")
class Observability:
    READY_TIMEOUT = 120.0
    TARGETS_TIMEOUT = 60.0

    def workdir(self, lab: Lab, comp: Component) -> Path:
        return lab.state.dir / comp.metadata.name

    def install(self, lab: Lab, comp: Component) -> dict[str, str]:
        containers = lab.backend.containers()
        api, jobs = scrape_targets(lab.backend_name, containers)
        if lab.backend_name == "hybrid":  # environments created before the service existed get it here
            lab.kube.apply_file(str(KWOK_METRICS_SERVICE))
        workdir = self.workdir(lab, comp)
        cluster_credentials(Path(lab.state.kubeconfig), workdir / "certs")
        render_observability(lab, comp, workdir, container_network(api), jobs)
        project = project_name(lab, comp)
        compose(project, workdir, "up", "-d", "--remove-orphans", timeout=900)
        endpoints = self.endpoints(lab, comp)
        wait_http(endpoints["prometheus"] + "/-/ready", self.READY_TIMEOUT)
        wait_http(endpoints["grafana"] + "/api/health", self.READY_TIMEOUT)
        return endpoints

    def endpoints(self, lab: Lab, comp: Component) -> dict[str, str]:
        project, workdir = project_name(lab, comp), self.workdir(lab, comp)
        return {"prometheus": _port(project, workdir, "prometheus", 9090),
                "grafana": _port(project, workdir, "grafana", 3000)}

    def uninstall(self, lab: Lab, comp: Component) -> None:
        workdir = self.workdir(lab, comp)
        if (workdir / "compose.yaml").exists():
            compose(project_name(lab, comp), workdir, "down", "-v", "--remove-orphans", timeout=300, check=False)

    def stop(self, lab: Lab, comp: Component) -> None:
        workdir = self.workdir(lab, comp)
        if (workdir / "compose.yaml").exists():
            compose(project_name(lab, comp), workdir, "stop", timeout=300, check=False)

    def start(self, lab: Lab, comp: Component) -> None:
        workdir = self.workdir(lab, comp)
        if (workdir / "compose.yaml").exists():
            compose(project_name(lab, comp), workdir, "start", timeout=300)
            endpoints = self.endpoints(lab, comp)  # host ports may change on restart
            lab.state.endpoints[comp.metadata.name] = endpoints
            wait_http(endpoints["prometheus"] + "/-/ready", self.READY_TIMEOUT)
            wait_http(endpoints["grafana"] + "/api/health", self.READY_TIMEOUT)

    def check(self, lab: Lab, comp: Component, *, functional: bool) -> str:
        try:
            endpoints = self.endpoints(lab, comp)
        except Exception as exc:  # noqa: BLE001
            raise ComponentError(f"containers not running ({exc})") from exc
        for name, path in (("prometheus", "/-/ready"), ("grafana", "/api/health")):
            status, body = http_get(endpoints[name] + path)
            if status != 200:
                raise ComponentError(f"{name} not ready at {endpoints[name]} (status {status})")
        if not functional:
            return f"prometheus {endpoints['prometheus']}, grafana {endpoints['grafana']}"
        deadline = time.monotonic() + self.TARGETS_TIMEOUT
        health: dict[str, str] = {}
        while time.monotonic() < deadline:
            status, body = http_get(endpoints["prometheus"] + "/api/v1/targets?state=active")
            if status == 200:
                active = json.loads(body).get("data", {}).get("activeTargets", [])
                health = {t["labels"]["job"]: t.get("health", "unknown") for t in active}
                if health.get("kube-apiserver") == "up" and all(h != "unknown" for h in health.values()):
                    break
            time.sleep(2)
        if health.get("kube-apiserver") != "up":
            raise ComponentError(f"Prometheus is not scraping the API server (targets: {health or 'none'})")
        down = sorted(j for j, h in health.items() if h != "up")
        up = sum(1 for h in health.values() if h == "up")
        detail = f"{up}/{len(health)} targets up"
        if down:
            detail += f" (down: {', '.join(down)})"
        return f"{detail}; prometheus {endpoints['prometheus']}, grafana {endpoints['grafana']}"
