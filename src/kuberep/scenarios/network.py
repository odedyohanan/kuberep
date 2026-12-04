"""Real data-plane network scenarios (type ``network``): requires real containers and a real network.

What is deployed (all objects carry the ownership label and ``kuberep.dev/run=<run id>``):

* a call graph of ``services`` fortio servers (Deployment + ClusterIP Service each):
    client-server  client -> svc0
    chain          client -> svc0 -> svc1 -> ... -> svc{N-1}
    fanout         client -> svc0 -> {svc1 .. svc{N-1}} (parallel)
  Leaf services answer with fortio's echo handler (port 8080). Inner services run fortio's
  multi-proxy (``-M``, port 8090) that forwards the request (path + query mirrored) to their
  downstream services; every Service exposes port 80 pointing at the right container port.
* a traffic generator Job: an init container runs ``fortio load`` at the configured QPS,
  concurrency, duration and payload and writes its JSON result (and optionally a per-request
  JSON access log) to an emptyDir; a tiny ``busybox`` container then prints the files with a
  separator so the result is read from the pod log without the human summary fortio writes to
  stderr being interleaved into the JSON.

Placement (``placement`` parameter) uses ``nodeSelector: kubernetes.io/hostname``:
    any         let kube-scheduler decide
    same-node   client and all services on one worker
    cross-node  alternate workers by call depth so *every* hop crosses nodes
The actual node of every pod is read back from the API and recorded (measured).

fortio facts used here (verified against fortio 1.77.0): JSON ``ActualQPS`` (float),
``ActualDuration`` (int ns), ``RequestedQPS`` (string), ``RetCodes`` (string keys; ``-1`` =
socket error), ``DurationHistogram`` (seconds; ``Percentiles[{Percentile, Value}]`` are
interpolated inside histogram buckets), ``Sizes`` (response bytes). Access log lines:
``{"latency": s, "timestamp": ns-epoch, "thread", "iter", "ok": bool, "details": "200"}``.
"""

from __future__ import annotations

import json
import logging
import re
import time
from dataclasses import dataclass, field
from typing import Any

from kubernetes.client.rest import ApiException

from ..errors import ConfigError, ExperimentError
from ..observe.events import collect_events
from ..observe.metrics import Metric, unavailable
from ..safety import OWNED_LABELS, RUN_LABEL
from .base import RunContext, ScenarioOutcome, ScenarioRunner, register_runner

log = logging.getLogger("kuberep.scenarios.network")

FORTIO_IMAGE = "fortio/fortio:1.77.0"  # Apache-2.0, multi-arch (amd64/arm64)
REPORT_IMAGE = "busybox:1.37.0"  # only used to `cat` result files (fortio image has no shell)
ENTRY_PORT = 80
ECHO_PORT = 8080
PROXY_PORT = 8090
RESULTS_DIR = "/results"
ACCESS_LOG_MARKER = "---kuberep-fortio-access-log---"
SERVICE_LABEL = "kuberep.dev/net-service"
ROLE_LABEL = "kuberep.dev/net-role"
HOSTNAME_LABEL = "kubernetes.io/hostname"
PERCENTILES = "50,90,95,99,99.9"
HIST_RESOLUTION_S = "0.0001"  # fortio default 1 ms buckets would blur sub-ms in-cluster latency
GRAPHS = ("client-server", "chain", "fanout")
PLACEMENTS = ("any", "same-node", "cross-node")


# ---------------------------------------------------------------------------- call graph


@dataclass
class GraphNode:
    logical: str  # svc0, svc1, ...  (stable, used to name fault targets)
    name: str  # Kubernetes object name (logical + run suffix)
    depth: int  # 0 = entry service called by the client
    downstream: list[str] = field(default_factory=list)  # Kubernetes names

    @property
    def is_leaf(self) -> bool:
        return not self.downstream


def run_suffix(run_id: str) -> str:
    """Short DNS-safe suffix from the run id (its random tail)."""
    tail = re.sub(r"[^a-z0-9]", "", run_id.lower().rsplit("-", 1)[-1])[:6]
    return tail or "run"


def build_graph(graph: str, services: int, suffix: str) -> list[GraphNode]:
    if graph not in GRAPHS:
        raise ConfigError(f"unknown call graph '{graph}'", hint=f"one of {', '.join(GRAPHS)}")
    if graph == "client-server":
        services = 1
    if services < 1:
        raise ConfigError("a call graph needs at least one service")
    if graph == "fanout" and services < 2:
        raise ConfigError("a fanout graph needs at least 2 services (1 entry + >=1 downstream)")
    nodes = [GraphNode(f"svc{i}", f"svc{i}-{suffix}", 0) for i in range(services)]
    if graph == "chain":
        for i, n in enumerate(nodes):
            n.depth = i
            if i + 1 < services:
                n.downstream = [nodes[i + 1].name]
    elif graph == "fanout":
        nodes[0].downstream = [n.name for n in nodes[1:]]
        for n in nodes[1:]:
            n.depth = 1
    return nodes


def resolve_target(nodes: list[GraphNode], target: str | int) -> GraphNode:
    """Map a fault target ('svc1', 1, 'entry', 'leaf') to a graph node."""
    t = str(target).strip()
    if t == "entry":
        return nodes[0]
    if t == "leaf":
        return nodes[-1]
    if t.isdigit():
        t = f"svc{t}"
    for n in nodes:
        if t in (n.logical, n.name):
            return n
    raise ConfigError(f"fault target '{target}' is not in the call graph",
                      hint=f"one of {', '.join(n.logical for n in nodes)}, entry, leaf")


def plan_placement(nodes: list[GraphNode], mode: str, workers: list[str]) -> dict[str, str | None]:
    """Return {'client': host, <k8s name>: host} (None = scheduler decides)."""
    if mode not in PLACEMENTS:
        raise ConfigError(f"unknown placement '{mode}'", hint=f"one of {', '.join(PLACEMENTS)}")
    plan: dict[str, str | None] = {"client": None, **{n.name: None for n in nodes}}
    if mode == "any":
        return plan
    if not workers:
        raise ConfigError("no schedulable worker nodes found for explicit placement")
    if mode == "same-node":
        return dict.fromkeys(plan, workers[0])
    if len(workers) < 2:
        raise ConfigError("placement 'cross-node' needs at least 2 schedulable nodes",
                          hint="use a multi-node topology such as three-node-dev")
    plan["client"] = workers[0]
    for n in nodes:  # client is depth -1 -> alternate so every hop crosses nodes
        plan[n.name] = workers[(n.depth + 1) % 2]
    return plan


# ---------------------------------------------------------------------------- rendering


def _labels(run_id: str, **extra: str) -> dict[str, str]:
    return {**OWNED_LABELS, RUN_LABEL: run_id, **extra}


def entry_url(nodes: list[GraphNode], namespace: str, echo_delay: str | None = None) -> str:
    url = f"http://{nodes[0].name}.{namespace}.svc.cluster.local:{ENTRY_PORT}/echo"
    if echo_delay and str(echo_delay) not in ("0", "0s", "0ms"):
        url += f"?delay={echo_delay}"
    return url


def render_service(node: GraphNode, *, namespace: str, run_id: str, replicas: int = 1,
                   host: str | None = None, grace_s: int = 5) -> list[dict[str, Any]]:
    labels = _labels(run_id, **{SERVICE_LABEL: node.name, ROLE_LABEL: "service"})
    args = ["server", "-redirect-port", "disabled"]
    target_port = ECHO_PORT
    if not node.is_leaf:
        dests = " ".join(f"http://{d}.{namespace}.svc.cluster.local:{ENTRY_PORT}" for d in node.downstream)
        args += ["-M", f"{PROXY_PORT} {dests}"]
        target_port = PROXY_PORT
    pod_spec: dict[str, Any] = {
        "terminationGracePeriodSeconds": grace_s,
        "containers": [{
            "name": "fortio",
            "image": FORTIO_IMAGE,
            "imagePullPolicy": "IfNotPresent",
            "args": args,
            "ports": [{"name": "echo", "containerPort": ECHO_PORT}]
            + ([] if node.is_leaf else [{"name": "proxy", "containerPort": PROXY_PORT}]),
            "readinessProbe": {"httpGet": {"path": "/echo", "port": ECHO_PORT},
                               "periodSeconds": 1, "failureThreshold": 2},
            "resources": {"requests": {"cpu": "20m", "memory": "16Mi"}, "limits": {"memory": "128Mi"}},
        }],
    }
    if host:
        pod_spec["nodeSelector"] = {HOSTNAME_LABEL: host}
    dep = {
        "apiVersion": "apps/v1", "kind": "Deployment",
        "metadata": {"name": node.name, "namespace": namespace, "labels": labels},
        "spec": {
            "replicas": replicas,
            "selector": {"matchLabels": {SERVICE_LABEL: node.name, RUN_LABEL: run_id}},
            "template": {"metadata": {"labels": labels}, "spec": pod_spec},
        },
    }
    svc = {
        "apiVersion": "v1", "kind": "Service",
        "metadata": {"name": node.name, "namespace": namespace, "labels": labels},
        "spec": {"selector": {SERVICE_LABEL: node.name, RUN_LABEL: run_id},
                 "ports": [{"name": "http", "port": ENTRY_PORT, "targetPort": target_port}]},
    }
    return [dep, svc]


def fortio_load_args(url: str, *, qps: float, concurrency: int, duration_s: float, timeout_s: float,
                     payload_bytes: int = 0, access_log: bool = False) -> list[str]:
    args = ["load", "-allow-initial-errors", "-quiet",
            "-json", f"{RESULTS_DIR}/fortio.json",
            "-qps", _num(qps), "-c", str(int(concurrency)), "-t", f"{_num(duration_s)}s",
            "-timeout", f"{_num(timeout_s)}s", "-p", PERCENTILES, "-r", HIST_RESOLUTION_S]
    if payload_bytes > 0:
        args += ["-payload-size", str(int(payload_bytes))]
    if access_log:
        args += ["-access-log-file", f"{RESULTS_DIR}/access.log", "-access-log-format", "json"]
    return args + [url]


def _num(v: float) -> str:
    return str(int(v)) if float(v).is_integer() else str(v)


def render_client(name: str, *, namespace: str, run_id: str, load_args: list[str],
                  host: str | None = None) -> dict[str, Any]:
    labels = _labels(run_id, **{ROLE_LABEL: "client"})
    report = (f"cat {RESULTS_DIR}/fortio.json; echo; "
              f"if [ -f {RESULTS_DIR}/access.log ]; then echo '{ACCESS_LOG_MARKER}'; cat {RESULTS_DIR}/access.log; fi")
    pod_spec: dict[str, Any] = {
        "restartPolicy": "Never",
        "terminationGracePeriodSeconds": 1,
        "volumes": [{"name": "results", "emptyDir": {}}],
        "initContainers": [{
            "name": "load", "image": FORTIO_IMAGE, "imagePullPolicy": "IfNotPresent", "args": load_args,
            "volumeMounts": [{"name": "results", "mountPath": RESULTS_DIR}],
            "resources": {"requests": {"cpu": "100m", "memory": "32Mi"}, "limits": {"memory": "256Mi"}},
        }],
        "containers": [{
            "name": "report", "image": REPORT_IMAGE, "imagePullPolicy": "IfNotPresent",
            "command": ["sh", "-c", report],
            "volumeMounts": [{"name": "results", "mountPath": RESULTS_DIR}],
            "resources": {"requests": {"cpu": "10m", "memory": "8Mi"}},
        }],
    }
    if host:
        pod_spec["nodeSelector"] = {HOSTNAME_LABEL: host}
    return {
        "apiVersion": "batch/v1", "kind": "Job",
        "metadata": {"name": name, "namespace": namespace, "labels": labels},
        "spec": {"backoffLimit": 0, "template": {"metadata": {"labels": labels}, "spec": pod_spec}},
    }


# ---------------------------------------------------------------------------- parsing


def split_report(text: str) -> tuple[str, str]:
    """Split the report container log into (fortio JSON text, access log text)."""
    if ACCESS_LOG_MARKER in text:
        head, _, tail = text.partition(ACCESS_LOG_MARKER)
        return head, tail
    return text, ""


def parse_fortio_json(text: str) -> dict[str, Any]:
    """Extract the fortio result object from a log/file text.

    Robust to leading/trailing noise and to fortio's stderr summary / JSON log lines being
    interleaved between the lines of the pretty-printed result (pod logs merge both streams).
    """
    dec = json.JSONDecoder()
    for m in re.finditer(r"(?m)^\{", text):
        try:
            obj, _ = dec.raw_decode(text, m.start())
        except json.JSONDecodeError:
            continue
        if isinstance(obj, dict) and "DurationHistogram" in obj:
            return obj
    # Fallback: keep only lines that can belong to pretty-printed JSON (indented, or bare braces).
    lines = text.splitlines()
    for i, line in enumerate(lines):
        if line.strip() != "{" or line != line.lstrip():
            continue
        kept = [line]
        for nxt in lines[i + 1:]:
            if nxt[:1] in (" ", "\t") or nxt.strip() in ("}", "},"):
                kept.append(nxt)
                if nxt == "}":
                    break
        try:
            obj = json.loads("\n".join(kept))
        except json.JSONDecodeError:
            continue
        if isinstance(obj, dict) and "DurationHistogram" in obj:
            return obj
    raise ExperimentError("no fortio JSON result found in load generator output")


def parse_access_log(text: str) -> list[dict[str, Any]]:
    rows = []
    for line in text.splitlines():
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            r = json.loads(line)
        except json.JSONDecodeError:
            continue
        if "timestamp" in r and "ok" in r:
            rows.append(r)
    rows.sort(key=lambda r: r["timestamp"])
    return rows


def is_success_code(code: str) -> bool:
    return str(code).isdigit() and 200 <= int(code) < 300


def fortio_metrics(res: dict[str, Any], *, prefix: str = "", payload_bytes: int = 0) -> list[Metric]:
    """Metrics from one fortio JSON result. All values come from real requests (measured)."""
    src = f"fortio {res.get('Version', '?')} load JSON"
    h = res.get("DurationHistogram") or {}
    codes = {str(k): int(v) for k, v in (res.get("RetCodes") or {}).items()}
    total = int(h.get("Count") or sum(codes.values()))
    ok = sum(v for k, v in codes.items() if is_success_code(k))
    errors = {k: v for k, v in codes.items() if not is_success_code(k)}
    dur_s = (res.get("ActualDuration") or 0) / 1e9
    p = prefix
    out = [
        Metric(name=f"{p}request_rate_actual_rps", value=round(float(res.get("ActualQPS") or 0), 3), unit="req/s",
               provenance="measured", source=src, description="ActualQPS: completed requests / actual duration"),
        Metric(name=f"{p}requests_total", value=total, unit="requests", provenance="measured", source=src),
        Metric(name=f"{p}requests_successful", value=ok, unit="requests", provenance="measured", source=src,
               description="HTTP 2xx responses"),
        Metric(name=f"{p}requests_failed", value=total - ok, unit="requests", provenance="measured", source=src,
               description="non-2xx responses and socket errors (code -1)"),
        Metric(name=f"{p}error_codes", value=errors, unit="count by code", provenance="measured", source=src),
        Metric(name=f"{p}success_ratio", value=round(ok / total, 6) if total else None, unit="ratio",
               provenance="derived", source=src, reason=None if total else "no requests completed"),
    ]
    pct = {float(x["Percentile"]): float(x["Value"]) for x in h.get("Percentiles") or []}
    for key, label in ((50.0, "p50"), (90.0, "p90"), (95.0, "p95"), (99.0, "p99"), (99.9, "p999")):
        if key in pct:
            out.append(Metric(name=f"{p}latency_{label}_ms", value=round(pct[key] * 1000, 4), unit="ms",
                              provenance="measured", source=src, samples=total,
                              description="client-observed request latency (fortio histogram percentile, "
                                          "interpolated within buckets; includes error responses)"))
        else:
            out.append(unavailable(f"{p}latency_{label}_ms", "percentile not reported by fortio", "ms"))
    for k, label in (("Min", "min"), ("Avg", "mean"), ("Max", "max")):
        if h.get(k) is not None and total:
            out.append(Metric(name=f"{p}latency_{label}_ms", value=round(float(h[k]) * 1000, 4), unit="ms",
                              provenance="measured", source=src, samples=total))
    if dur_s > 0:
        out.append(Metric(name=f"{p}throughput_success_rps", value=round(ok / dur_s, 3), unit="req/s",
                          provenance="derived", source=src, description="successful requests / actual duration"))
        sizes = res.get("Sizes") or {}
        if sizes.get("Sum") is not None:
            out.append(Metric(name=f"{p}throughput_response_bytes_per_s", value=round(float(sizes["Sum"]) / dur_s, 1),
                              unit="B/s", provenance="derived", source=src,
                              description="response bytes (headers+body as counted by fortio) / actual duration"))
        if payload_bytes:
            out.append(Metric(name=f"{p}throughput_request_bytes_per_s", value=round(payload_bytes * total / dur_s, 1),
                              unit="B/s", provenance="derived", source=src,
                              description="request payload bytes x requests / actual duration"))
    out.append(Metric(name=f"{p}load_duration_s", value=round(dur_s, 3), unit="s", provenance="measured", source=src))
    return out


def requested_qps(res: dict[str, Any]) -> float | None:
    try:
        v = float(res.get("RequestedQPS"))
    except (TypeError, ValueError):
        return None  # "max"
    return v if v > 0 else None


def strip_result(res: dict[str, Any]) -> dict[str, Any]:
    """Drop bulky / non-informative fields (random payload bytes) before storing the artifact."""
    return {k: v for k, v in res.items() if k not in ("Payload",)}


# ---------------------------------------------------------------------------- cluster helpers


def schedulable_workers(ctx: RunContext) -> list[str]:
    """Ready nodes that accept ordinary pods; real workers first, sorted by name."""
    out = []
    for n in ctx.kube.nodes():
        labels = n.metadata.labels or {}
        if labels.get("type") == "kwok" or labels.get("kuberep.dev/node-kind") == "virtual":
            continue
        if any(t.effect in ("NoSchedule", "NoExecute") for t in (n.spec.taints or [])):
            continue
        if not any(c.type == "Ready" and c.status == "True" for c in n.status.conditions or []):
            continue
        out.append((labels.get("kuberep.dev/node-kind") != "real", n.metadata.name))
    return [name for _, name in sorted(out)]


def check_data_plane(ctx: RunContext, timeout: float = 240) -> None:
    """Service networking needs kube-proxy and CoreDNS Ready on every node; fail clearly otherwise.

    Observed on a Docker VM shared by many kind clusters: kube-proxy crash-loops with
    ``fsnotify watcher init: too many open files`` (fs.inotify.max_user_instances exhausted), the
    cluster still looks Ready, and every request fails with DNS timeouts.
    """
    from ..errors import ExperimentError as _E

    def ok() -> bool:
        pods = ctx.kube.core.list_namespaced_pod("kube-system").items
        sel = [p for p in pods if (p.metadata.labels or {}).get("k8s-app") in ("kube-proxy", "kube-dns")]
        return bool(sel) and all(pod_ready(p) for p in sel)

    try:
        ctx.kube.wait_for("kube-proxy and CoreDNS Ready", ok, timeout, interval=2.0, error=_E)
    except _E as exc:
        raise ExperimentError(
            f"cluster data plane not ready: {exc}",
            hint="check `kubectl -n kube-system logs -l k8s-app=kube-proxy`; 'too many open files' means the "
                 "container VM's fs.inotify.max_user_instances is exhausted (kind known issue)") from exc


def pods_of(ctx: RunContext, selector: str) -> list[Any]:
    return ctx.kube.core.list_namespaced_pod(ctx.namespace, label_selector=selector).items


def pod_ready(pod: Any) -> bool:
    return pod.metadata.deletion_timestamp is None and any(
        c.type == "Ready" and c.status == "True" for c in (pod.status.conditions or []))


def wait_services(ctx: RunContext, nodes: list[GraphNode], replicas: int, timeout: float) -> float:
    def ready() -> bool:
        return all(ctx.kube.deployment_ready(ctx.namespace, n.name)
                   and ctx.kube.service_has_endpoints(ctx.namespace, n.name) for n in nodes)

    from ..errors import ExperimentTimeout

    return ctx.kube.wait_for(f"{len(nodes)} call-graph service(s) ready", ready, timeout, interval=0.5,
                             error=ExperimentTimeout)


def job_pod(ctx: RunContext, job: str) -> Any | None:
    pods = pods_of(ctx, f"job-name={job}")
    return pods[0] if pods else None


def load_started_at(pod: Any) -> bool:
    for s in (pod.status.init_container_statuses or []) if pod and pod.status else []:
        if s.name == "load" and (s.state.running or s.state.terminated):
            return True
    return False


def wait_job(ctx: RunContext, job: str, deadline: float) -> str:
    """Wait for the load Job to finish; return its pod name. Raises on failure/timeout."""
    from ..errors import ExperimentTimeout

    while True:
        j = ctx.kube.batch.read_namespaced_job(job, ctx.namespace)
        st = j.status
        if st.succeeded:
            break
        if st.failed:
            pod = job_pod(ctx, job)
            detail = ""
            if pod is not None:
                for s in (pod.status.init_container_statuses or []) + (pod.status.container_statuses or []):
                    t = s.state.terminated
                    if t and t.exit_code:
                        detail = f" ({s.name} exited {t.exit_code}: {t.reason})"
                        try:
                            tail = ctx.kube.core.read_namespaced_pod_log(
                                pod.metadata.name, ctx.namespace, container=s.name, tail_lines=20)
                            ctx.artifacts.text(f"load-{s.name}-failed.log", tail)
                            detail += "; last output: " + " | ".join(tail.strip().splitlines()[-3:])
                        except ApiException:
                            pass
            raise ExperimentError(f"load generator job {job} failed{detail}")
        if time.monotonic() > deadline:
            raise ExperimentTimeout(f"load generator job {job} did not finish in time")
        time.sleep(1.0)
    pod = job_pod(ctx, job)
    if pod is None:
        raise ExperimentError(f"load generator pod of job {job} not found")
    return pod.metadata.name


def read_report(ctx: RunContext, pod: str) -> str:
    try:
        return ctx.kube.core.read_namespaced_pod_log(pod, ctx.namespace, container="report")
    except ApiException as exc:
        raise ExperimentError(f"could not read load generator output: {exc.status} {exc.reason}") from exc


def placement_record(ctx: RunContext, nodes: list[GraphNode], client_pod: str | None,
                     plan: dict[str, str | None]) -> dict[str, Any]:
    """Actual node of every pod (measured from the API) and per-hop cross-node classification."""
    actual: dict[str, list[str]] = {}
    for n in nodes:
        actual[n.logical] = sorted({p.spec.node_name for p in pods_of(ctx, f"{SERVICE_LABEL}={n.name}")
                                    if p.spec.node_name})
    client_node = None
    if client_pod:
        try:
            client_node = ctx.kube.core.read_namespaced_pod(client_pod, ctx.namespace).spec.node_name
        except ApiException:
            client_node = None
    by_name = {n.name: n for n in nodes}
    hops = []
    edges = [("client", [client_node] if client_node else [], nodes[0])]
    for n in nodes:
        for d in n.downstream:
            edges.append((n.logical, actual[n.logical], by_name[d]))
    for src, src_nodes, dst in edges:
        dst_nodes = actual[dst.logical]
        if len(src_nodes) == 1 and len(dst_nodes) == 1:
            kind = "cross-node" if src_nodes[0] != dst_nodes[0] else "same-node"
        else:
            kind = "mixed" if src_nodes and dst_nodes else "unknown"
        hops.append({"from": src, "to": dst.logical, "from_nodes": src_nodes, "to_nodes": dst_nodes, "hop": kind})
    return {"plan": {("client" if k == "client" else next(n.logical for n in nodes if n.name == k)): v
                     for k, v in plan.items()},
            "client_node": client_node, "services": actual, "hops": hops}


# ---------------------------------------------------------------------------- Chaos Mesh (optional)

CHAOS_API = ("chaos-mesh.org", "v1alpha1", "networkchaos")


def render_network_chaos(name: str, *, namespace: str, run_id: str, service: str, delay_ms: float,
                         jitter_ms: float = 0) -> dict[str, Any]:
    """NetworkChaos delaying all egress packets of one call-graph service's pods (no duration:
    active until deleted, so the runner controls exactly when it starts and stops)."""
    delay: dict[str, Any] = {"latency": f"{_num(delay_ms)}ms", "correlation": "0"}
    if jitter_ms:
        delay["jitter"] = f"{_num(jitter_ms)}ms"
    return {
        "apiVersion": "chaos-mesh.org/v1alpha1", "kind": "NetworkChaos",
        "metadata": {"name": name, "namespace": namespace, "labels": _labels(run_id)},
        "spec": {"action": "delay", "mode": "all",
                 "selector": {"namespaces": [namespace],
                              "labelSelectors": {SERVICE_LABEL: service, RUN_LABEL: run_id}},
                 "delay": delay},
    }


def wait_chaos_injected(ctx: RunContext, name: str, timeout: float = 120) -> float:
    group, version, plural = CHAOS_API

    def injected() -> bool:
        obj = ctx.kube.custom.get_namespaced_custom_object(group, version, ctx.namespace, plural, name)
        conds = (obj.get("status") or {}).get("conditions") or []
        return any(c.get("type") == "AllInjected" and c.get("status") == "True" for c in conds)

    from ..errors import ExperimentTimeout

    return round(ctx.kube.wait_for(f"NetworkChaos {name} injected", injected, timeout, interval=1.0,
                                   error=ExperimentTimeout), 3)


def delete_network_chaos(ctx: RunContext) -> None:
    ctx.kube.kubectl("delete", "networkchaos.chaos-mesh.org", "-n", ctx.namespace, "-l",
                     f"{RUN_LABEL}={ctx.run_id}", "--ignore-not-found", "--wait=true", "--timeout=90s",
                     check=False, timeout=120)


# ---------------------------------------------------------------------------- runner


@dataclass
class Deployment:
    nodes: list[GraphNode]
    plan: dict[str, str | None]
    objects: list[dict[str, Any]]
    setup_s: float
    url: str


@register_runner
class NetworkRunner(ScenarioRunner):
    TYPE = "network"
    ACCESS_LOG_DEFAULT = False

    # -- parameters -------------------------------------------------------------------

    def settings(self, ctx: RunContext) -> dict[str, Any]:
        p = ctx.params
        s = {
            "graph": str(p.get("graph", "client-server")),
            "services": int(p.get("services", 1)),
            "replicas": int(p.get("replicas", 1)),
            "placement": str(p.get("placement", "any")),
            "qps": float(p.get("qps", 50)),
            "concurrency": int(p.get("concurrency", 4)),
            "duration_s": float(p.get("duration_s", 20)),
            "payload_bytes": int(p.get("payload_bytes", 0)),
            "request_timeout_s": float(p.get("request_timeout_s", 3)),
            "echo_delay": str(p.get("echo_delay") or "0"),
            "termination_grace_s": int(p.get("termination_grace_s", 5)),
            "access_log": bool(p.get("access_log", self.ACCESS_LOG_DEFAULT)),
            "ready_timeout_s": float(p.get("ready_timeout_s", 180)),
            "inject_delay_ms": float(p.get("inject_delay_ms") or 0),
            "inject_jitter_ms": float(p.get("inject_jitter_ms") or 0),
            "inject_target": str(p.get("inject_target") or "leaf"),
        }
        if s["concurrency"] < 1 or s["duration_s"] <= 0 or s["replicas"] < 1:
            raise ConfigError("concurrency, duration_s and replicas must be positive")
        return s

    # -- phases -------------------------------------------------------------------------

    def deploy(self, ctx: RunContext, s: dict[str, Any]) -> Deployment:
        nodes = build_graph(s["graph"], s["services"], run_suffix(ctx.run_id))
        check_data_plane(ctx)
        workers = schedulable_workers(ctx) if s["placement"] != "any" else []
        plan = plan_placement(nodes, s["placement"], workers)
        objs: list[dict[str, Any]] = []
        for n in nodes:
            objs += render_service(n, namespace=ctx.namespace, run_id=ctx.run_id, replicas=s["replicas"],
                                   host=plan[n.name], grace_s=s["termination_grace_s"])
        t0 = time.monotonic()
        ctx.kube.apply_objects(objs)
        wait_services(ctx, nodes, s["replicas"], s["ready_timeout_s"])
        return Deployment(nodes, plan, objs, round(time.monotonic() - t0, 3),
                          entry_url(nodes, ctx.namespace, s["echo_delay"]))

    def client_job(self, ctx: RunContext, d: Deployment, s: dict[str, Any], name: str,
                   access_log: bool | None = None) -> dict[str, Any]:
        args = fortio_load_args(d.url, qps=s["qps"], concurrency=s["concurrency"], duration_s=s["duration_s"],
                                timeout_s=s["request_timeout_s"], payload_bytes=s["payload_bytes"],
                                access_log=s["access_log"] if access_log is None else access_log)
        return render_client(name, namespace=ctx.namespace, run_id=ctx.run_id, load_args=args,
                             host=d.plan.get("client"))

    def run_load(self, ctx: RunContext, job: dict[str, Any], deadline: float,
                 during: Any = None) -> tuple[dict[str, Any], list[dict[str, Any]], str, dict[str, Any]]:
        """Submit the load Job, optionally call ``during(pod)`` once load has started, return results."""
        name = job["metadata"]["name"]
        ctx.kube.apply_objects([job])
        side: dict[str, Any] = {}
        if during is not None:
            from ..errors import ExperimentTimeout

            while True:
                pod = job_pod(ctx, name)
                if pod is not None and load_started_at(pod):
                    side = during(pod) or {}
                    break
                if time.monotonic() > deadline:
                    raise ExperimentTimeout("load generator never started")
                time.sleep(0.1)
        pod_name = wait_job(ctx, name, deadline)
        text = read_report(ctx, pod_name)
        fortio_text, access_text = split_report(text)
        res = parse_fortio_json(fortio_text)
        return res, parse_access_log(access_text), pod_name, side

    # -- main ---------------------------------------------------------------------------

    def run(self, ctx: RunContext) -> ScenarioOutcome:
        s = self.settings(ctx)
        deadline = time.monotonic() + ctx.timeout
        d = self.deploy(ctx, s)
        ctx.artifacts.yaml("rendered-objects.yaml", {"workload_objects": d.objects})
        job = self.client_job(ctx, d, s, f"load-{run_suffix(ctx.run_id)}")
        ctx.artifacts.yaml("load-job.yaml", job)
        res, access, pod, _ = self.run_load(ctx, job, deadline)
        if s["inject_delay_ms"] <= 0:
            return self.finish(ctx, s, d, res, access, pod)
        # latency injection: the first load is the baseline; repeat it with a Chaos Mesh delay applied
        target = resolve_target(d.nodes, s["inject_target"])
        chaos = render_network_chaos(f"delay-{run_suffix(ctx.run_id)}", namespace=ctx.namespace, run_id=ctx.run_id,
                                     service=target.name, delay_ms=s["inject_delay_ms"],
                                     jitter_ms=s["inject_jitter_ms"])
        ctx.artifacts.yaml("network-chaos.yaml", chaos)
        ctx.kube.apply_objects([chaos])
        injected_s = wait_chaos_injected(ctx, chaos["metadata"]["name"], timeout=120)
        job2 = self.client_job(ctx, d, s, f"load-delay-{run_suffix(ctx.run_id)}")
        res2, access2, pod2, _ = self.run_load(ctx, job2, deadline)
        delete_network_chaos(ctx)
        ctx.artifacts.json("fortio-baseline.json", strip_result(res))
        base = {m.name: m for m in fortio_metrics(res, prefix="baseline_", payload_bytes=s["payload_bytes"])}
        extra = list(base.values())
        inj = {m.name: m for m in fortio_metrics(res2, payload_bytes=s["payload_bytes"])}
        for q in ("p50", "p90", "p99"):
            b, i = base.get(f"baseline_latency_{q}_ms"), inj.get(f"latency_{q}_ms")
            if b and i and b.value is not None and i.value is not None:
                extra.append(Metric(name=f"latency_delta_{q}_ms", value=round(i.value - b.value, 4), unit="ms",
                                    provenance="derived", source="fortio (injected run minus baseline run)",
                                    description=f"configured delay {s['inject_delay_ms']} ms on {target.logical}"))
        extra.append(Metric(name="chaos_injected_after_s", value=injected_s, unit="s", provenance="measured",
                            source="NetworkChaos status condition AllInjected (1 s poll)"))
        notes = [f"latency injection: Chaos Mesh NetworkChaos delay {s['inject_delay_ms']} ms "
                 f"(jitter {s['inject_jitter_ms']} ms) on all egress traffic of {target.logical}'s pods; "
                 "unprefixed metrics are from the injected run, baseline_* from the run before injection"]
        return self.finish(ctx, s, d, res2, access2, pod2, extra_metrics=extra, notes=notes)

    def cleanup(self, ctx: RunContext) -> dict[str, Any]:
        if ctx.params.get("inject_delay_ms"):
            delete_network_chaos(ctx)  # first, so Chaos Mesh can recover the pods before they go away
        return super().cleanup(ctx)

    def finish(self, ctx: RunContext, s: dict[str, Any], d: Deployment, res: dict[str, Any],
               access: list[dict[str, Any]], pod: str, *, extra_metrics: list[Metric] | None = None,
               notes: list[str] | None = None, details: dict[str, Any] | None = None) -> ScenarioOutcome:
        placement = placement_record(ctx, d.nodes, pod, d.plan)
        ctx.artifacts.json("fortio.json", strip_result(res))
        if access:
            ctx.artifacts.jsonl("access-log.jsonl", access)
        ctx.artifacts.json("placement.json", placement)
        events = collect_events(ctx.kube, ctx.namespace)
        ctx.artifacts.jsonl("events.jsonl", events)
        metrics = fortio_metrics(res, payload_bytes=s["payload_bytes"])
        hops = placement["hops"]
        metrics += [
            Metric(name="call_graph_services", value=len(d.nodes), unit="services", provenance="measured",
                   source="Kubernetes API"),
            Metric(name="hops_cross_node", value=sum(h["hop"] == "cross-node" for h in hops), unit="hops",
                   provenance="measured", source="pod spec.nodeName",
                   description=f"of {len(hops)} hops (client->entry and service->downstream)"),
            Metric(name="hops_same_node", value=sum(h["hop"] == "same-node" for h in hops), unit="hops",
                   provenance="measured", source="pod spec.nodeName"),
            Metric(name="services_ready_s", value=d.setup_s, unit="s", provenance="measured",
                   source="client-side poll of Deployment/Endpoints (0.5 s interval)",
                   description="apply -> all call-graph Deployments available with endpoints"),
            Metric(name="kubernetes_events", value=len(events), unit="events", provenance="measured",
                   source="events.k8s.io/v1"),
        ]
        metrics += extra_metrics or []
        ok_ratio = next((m.value for m in metrics if m.name == "success_ratio"), None)
        status = "succeeded"
        error = None
        if not res.get("DurationHistogram", {}).get("Count"):
            status, error = "failed", "load generator completed zero requests"
        limitations = [
            "kind nodes are containers sharing one host kernel/VM: cross-node hops traverse virtual bridges and "
            "veths, not physical links. Absolute latency numbers are specific to this host.",
            "Load generator and services share host CPUs; at high QPS/concurrency the generator can be the bottleneck.",
        ]
        if s["placement"] == "cross-node" and any(h["hop"] != "cross-node" for h in hops):
            limitations.append("requested cross-node placement was not achieved for every hop (see placement.json)")
        return ScenarioOutcome(
            status=status, error=error, metrics=metrics,
            semantic_notes=(notes or []) + [
                f"call graph '{s['graph']}' with {len(d.nodes)} fortio service(s); leaf services echo, inner services "
                "forward via fortio multi-proxy (-M, parallel fan-out)",
                "latency percentiles are fortio histogram estimates (interpolated within buckets) over all requests, "
                "including errors",
            ],
            limitations=limitations,
            inputs={"graph": s["graph"], "services": [n.logical for n in d.nodes], "placement": s["placement"],
                    "url_path": d.url.split(".svc.cluster.local", 1)[-1], "images": [FORTIO_IMAGE, REPORT_IMAGE],
                    "requested_qps": requested_qps(res), "fortio_version": res.get("Version"),
                    "success_ratio": ok_ratio},
            details={"placement": placement, **(details or {})},
        )
