# Profile: network-research

Status: **experimental** (see "Validation" for exactly what was run).

Real container networking on kind: a configurable microservice call graph receives real HTTP
traffic from a load generator, and request rate, success, errors, latency percentiles and
throughput are **measured** from the requests themselves. Placement (same node vs cross node) is
controlled and recorded.

| | |
|---|---|
| backend | `kind` (capabilities `real-containers`, `real-network`) |
| topology | `three-node-dev`: control plane + 2 workers (`worker-a`/zone-a, `worker-b`/zone-b) |
| components | none required; optional `chaos-mesh` (for `latency-injection`) |
| scenarios | `client-server`, `microservice-chain`, `microservice-fanout`, `cross-node`, `latency-injection` |
| images | `fortio/fortio:1.77.0` (Apache-2.0, multi-arch), `busybox:1.37.0` (result `cat` only) |

```bash
kuberep up network-research --name net
kuberep run -e net --scenario client-server --smoke
kuberep run -e net --scenario microservice-chain -p services=4 -p placement=cross-node -p qps=200
kuberep run -e net --scenario cross-node -p placement=same-node   # compare with the default cross-node
kuberep down -e net -y
```

```python
from kuberep import Lab
with Lab("network-research", name="net") as lab:
    r = lab.run("microservice-fanout", parameters={"services": 4, "qps": 100, "duration_s": 20})
    print(r.value("latency_p99_ms"), r.value("requests_failed"))
```

## How it works

* **Call graph** - one Deployment + ClusterIP Service per node of the graph, all running the fortio
  server. Leaves answer with fortio's echo handler; inner nodes run fortio's multi-proxy (`-M`,
  path and query mirrored, parallel fan-out), so a request really traverses every service.
  `graph=client-server|chain|fanout`, `services=N`, `replicas=R`, `echo_delay=5ms` (server-side delay
  at the leaf, via the mirrored `?delay=` query).
* **Traffic** - a Job whose init container runs `fortio load -json <file>` at `qps` (0 = max),
  `concurrency`, `duration_s`, `payload_bytes` (>0 = POST with random body), `request_timeout_s`.
  The JSON (and optional per-request access log) is written to an emptyDir and printed by a
  `busybox cat` container, so the human summary fortio prints on stderr is never mixed into the
  JSON. The parser still tolerates interleaved log lines (unit-tested).
* **Placement** - `placement=any|same-node|cross-node` via `nodeSelector: kubernetes.io/hostname`.
  `cross-node` alternates the two workers by call depth so every hop crosses nodes. The node of every
  pod is read back from the API; `hops_cross_node` / `hops_same_node` and `placement.json` record
  what actually happened.

## Metrics

| metric | provenance | definition |
|---|---|---|
| `request_rate_actual_rps` | measured | fortio `ActualQPS` |
| `requests_total` / `requests_successful` / `requests_failed` | measured | from `RetCodes`; success = HTTP 2xx; socket errors are code `-1` |
| `error_codes` | measured | non-2xx counts by code |
| `latency_{p50,p90,p95,p99,p999}_ms` | measured | client-observed latency, fortio histogram percentile (interpolated within buckets, includes errors) |
| `latency_{min,mean,max}_ms` | measured | fortio histogram |
| `success_ratio`, `throughput_success_rps`, `throughput_*_bytes_per_s` | derived | from the above and `ActualDuration` |
| `hops_cross_node`, `hops_same_node`, `call_graph_services` | measured | pod `spec.nodeName` |
| `services_ready_s` | measured | apply -> all Deployments available with endpoints (0.5 s poll) |
| `baseline_*`, `latency_delta_*_ms`, `chaos_injected_after_s` | measured / derived | `latency-injection` only |

Artifacts per run: `fortio.json`, `placement.json`, `events.jsonl`, `rendered-objects.yaml`,
`load-job.yaml`, plus the standard `summary.json`, `metrics.json/.csv`, `report.md`.

## Footprint

See the measured numbers in `docs/engineering/evidence/agent-f-network.md` (filled from real runs
only).

## Limitations

* All kind nodes are containers on one VM: "cross-node" means kind bridge + kindnet veth routing,
  not a physical link. Absolute latencies are host-specific; compare runs on the same host only.
* The load generator shares CPUs with the services; at high QPS it can be the bottleneck
  (`request_rate_actual_rps` below the requested QPS tells you so).
* fortio's multi-proxy fans out in parallel and returns the concatenated bodies; it is a traffic
  shape, not an application model. No per-hop latency breakdown (no tracing).
* Many concurrent kind clusters on one Docker VM can exhaust `fs.inotify.max_user_instances`
  (default 128): nodes then fail to register and kube-proxy crash-loops with
  `fsnotify watcher init: too many open files`. Raising the limit is a host VM setting
  (kind "known issues"); KubeREP does not change it for you.
* Chaos Mesh / Containerlab: see `docs/engineering/evidence/agent-f-network.md` for their status.
