"""Host diagnostics: what can this machine run?"""

from __future__ import annotations

import os
import platform
import shutil
import urllib.request
from typing import Any

from . import tools

# Platforms on which the test-suite has actually been executed (keep honest; see docs).
VALIDATED_PLATFORMS = {("Darwin", "arm64")}

REQUIRED = {"docker": "all managed backends", "kubectl": "all backends"}
OPTIONAL = {
    "kind": "kind and hybrid backends",
    "kwokctl": "kwok backend",
    "helm": "Volcano / Kueue / Chaos Mesh components",
}


def _docker() -> dict[str, Any]:
    from .backends import docker
    from .resources import docker_capacity

    if not tools.which("docker"):
        return {"ok": False, "error": "docker CLI not found", "hint": tools.INSTALL_HINTS["docker"]}
    info = docker.info()
    if info is None:
        host = os.environ.get("DOCKER_HOST")
        return {"ok": False, "error": "container runtime not reachable"
                + (f" at DOCKER_HOST={host}" if host else ""),
                "hint": "start Docker Desktop / `colima start`, or fix DOCKER_HOST / `docker context use`"}
    mem_gb = round(info.get("MemTotal", 0) / 2**30, 1)
    out: dict[str, Any] = {
        "ok": True,
        "server_version": info.get("ServerVersion"),
        "operating_system": info.get("OperatingSystem"),
        "os_type": info.get("OSType"),
        "architecture": info.get("Architecture"),
        "cpus": info.get("NCPU"),
        "memory_gb": mem_gb,
        "cgroup_version": info.get("CgroupVersion"),
        "containers_running": info.get("ContainersRunning"),
    }
    cap = docker_capacity()
    if cap is not None:
        out["memory_used_by_containers_gb"] = round(cap.used_mib / 1024, 1)
        out["memory_available_gb"] = round(cap.available_mib / 1024, 1)
    warnings = []
    if mem_gb and mem_gb < 6:
        warnings.append("less than 6 GB for containers: hybrid profiles with Volcano/Kueue may not fit "
                        "(e.g. `colima start --memory 8`)")
    if (info.get("NCPU") or 0) < 4:
        warnings.append("fewer than 4 CPUs for containers: environment start-up will be slow")
    if cap is not None and cap.available_mib < 2048:
        warnings.append(f"only {cap.available_mib / 1024:.1f} GB of container memory free; stop other "
                        "environments (`kuberep status --all`) before starting a new one")
    if warnings:
        out["warnings"] = warnings
    return out


def _profile_fit(capacity_ok: bool) -> dict[str, Any]:
    """Estimated memory of each catalog profile at its default topology vs. free Docker memory."""
    from .catalog import Catalog
    from .resources import docker_capacity, estimate

    try:
        cat = Catalog.load()
    except Exception as exc:  # noqa: BLE001 - doctor must not crash on a broken user catalog
        return {"error": f"catalog not loadable: {exc}"}
    cap = docker_capacity() if capacity_ok else None
    out: dict[str, Any] = {}
    for name, prof in sorted(cat.profiles.items()):
        try:
            est = estimate(prof.spec.backend, cat.resolve_topology(prof.spec.topology), prof.spec.resources)
        except Exception:  # noqa: BLE001
            continue
        if est is None:
            continue
        row: dict[str, Any] = {"estimated_memory_mib": est.memory_mib}
        if cap is not None:
            row["fits_now"] = est.memory_mib <= cap.available_mib
        out[name] = row
    return out


def _network() -> dict[str, Any]:
    try:
        urllib.request.urlopen("https://registry.k8s.io/v2/", timeout=5)  # noqa: S310
        return {"ok": True}
    except Exception as exc:  # noqa: BLE001
        # a 401 from the registry still proves connectivity
        if "401" in str(exc):
            return {"ok": True}
        if "CERTIFICATE_VERIFY_FAILED" in str(exc):
            return {"ok": True, "warning": "registry reachable, but Python TLS verification failed (TLS-intercepting "
                    "proxy?). Set SSL_CERT_FILE to your CA bundle for `kuberep traces fetch`."}
        return {"ok": False, "error": f"cannot reach registry.k8s.io ({type(exc).__name__}); image pulls will fail"}


def run_doctor() -> dict[str, Any]:
    sysname, machine = platform.system(), platform.machine()
    total, _, free = shutil.disk_usage(os.path.expanduser("~"))
    report: dict[str, Any] = {
        "host": {
            "os": sysname,
            "arch": machine,
            "python": platform.python_version(),
            "cpus": os.cpu_count(),
            "disk_free_gb": round(free / 2**30, 1),
            "platform_validated": (sysname, machine) in VALIDATED_PLATFORMS,
        },
        "tools": {},
        "container_runtime": _docker(),
        "network": _network(),
        "kubeconfig_policy": "KubeREP never uses your default kubeconfig; each environment has its own under "
        "KUBEREP_HOME",
    }
    ok = report["container_runtime"]["ok"]
    for t, why in {**REQUIRED, **OPTIONAL}.items():
        v = tools.tool_version(t)
        report["tools"][t] = {"found": tools.which(t) is not None, "version": v, "needed_for": why,
                              "required": t in REQUIRED}
        if t in REQUIRED and not tools.which(t):
            ok = False
    if not report["host"]["platform_validated"]:
        report["host"]["note"] = "the KubeREP test-suite has not been run on this OS/arch; see each profile's platforms_validated"
    if report["host"]["disk_free_gb"] < 10:
        report["host"]["warning"] = "less than 10 GB free disk"
    backends = {
        "kind": ok and report["tools"]["kind"]["found"],
        "hybrid": ok and report["tools"]["kind"]["found"],
        "kwok": ok and report["tools"]["kwokctl"]["found"],
    }
    report["backends_available"] = backends
    report["profile_memory_estimates"] = _profile_fit(report["container_runtime"]["ok"])
    report["ok"] = bool(ok and any(backends.values()))
    return report
