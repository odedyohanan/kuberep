# Experiment report: latency-injection

- id: `20261204-103117-latency-injection-62f6f3`
- scenario: `latency-injection`
- profile: `network-research`
- scheduling stack: `-`
- status: **succeeded**
- duration: 31.8s

## Inputs (deterministic)

```json
{
  "graph": "chain",
  "services": [
    "svc0",
    "svc1"
  ],
  "placement": "any",
  "url_path": ":80/echo",
  "images": [
    "fortio/fortio:1.77.0",
    "busybox:1.37.0"
  ],
  "requested_qps": 50.0,
  "fortio_version": "1.77.0",
  "success_ratio": 1.0,
  "parameters": {
    "graph": "chain",
    "services": 2,
    "replicas": 1,
    "placement": "any",
    "qps": 50.0,
    "concurrency": 2,
    "duration_s": 10.0,
    "payload_bytes": 0,
    "request_timeout_s": 3.0,
    "echo_delay": "0",
    "termination_grace_s": 5,
    "access_log": false,
    "ready_timeout_s": 180.0,
    "inject_delay_ms": 50.0,
    "inject_jitter_ms": 0.0,
    "inject_target": "leaf"
  },
  "switch_strategy": null
}
```

## Metrics

| metric | value | unit | provenance | source |
|---|---|---|---|---|
| request_rate_actual_rps | 39.476 | req/s | measured | fortio 1.77.0 load JSON |
| requests_total | 396 | requests | measured | fortio 1.77.0 load JSON |
| requests_successful | 396 | requests | measured | fortio 1.77.0 load JSON |
| requests_failed | 0 | requests | measured | fortio 1.77.0 load JSON |
| error_codes | {} | count by code | measured | fortio 1.77.0 load JSON |
| success_ratio | 1.0 | ratio | derived | fortio 1.77.0 load JSON |
| latency_p50_ms | 52.0408 | ms | measured | fortio 1.77.0 load JSON |
| latency_p90_ms | 53.492 | ms | measured | fortio 1.77.0 load JSON |
| latency_p95_ms | 53.6735 | ms | measured | fortio 1.77.0 load JSON |
| latency_p99_ms | 53.8186 | ms | measured | fortio 1.77.0 load JSON |
| latency_p999_ms | 53.8512 | ms | measured | fortio 1.77.0 load JSON |
| latency_min_ms | 50.2358 | ms | measured | fortio 1.77.0 load JSON |
| latency_mean_ms | 50.6584 | ms | measured | fortio 1.77.0 load JSON |
| latency_max_ms | 53.8549 | ms | measured | fortio 1.77.0 load JSON |
| throughput_success_rps | 39.476 | req/s | derived | fortio 1.77.0 load JSON |
| throughput_response_bytes_per_s | 2960.7 | B/s | derived | fortio 1.77.0 load JSON |
| load_duration_s | 10.031 | s | measured | fortio 1.77.0 load JSON |
| call_graph_services | 2 | services | measured | Kubernetes API |
| hops_cross_node | 0 | hops | measured | pod spec.nodeName |
| hops_same_node | 2 | hops | measured | pod spec.nodeName |
| services_ready_s | 1.155 | s | measured | client-side poll of Deployment/Endpoints (0.5 s interval) |
| kubernetes_events | 313 | events | measured | events.k8s.io/v1 |
| baseline_request_rate_actual_rps | 49.994 | req/s | measured | fortio 1.77.0 load JSON |
| baseline_requests_total | 500 | requests | measured | fortio 1.77.0 load JSON |
| baseline_requests_successful | 500 | requests | measured | fortio 1.77.0 load JSON |
| baseline_requests_failed | 0 | requests | measured | fortio 1.77.0 load JSON |
| baseline_error_codes | {} | count by code | measured | fortio 1.77.0 load JSON |
| baseline_success_ratio | 1.0 | ratio | derived | fortio 1.77.0 load JSON |
| baseline_latency_p50_ms | 0.378 | ms | measured | fortio 1.77.0 load JSON |
| baseline_latency_p90_ms | 0.5769 | ms | measured | fortio 1.77.0 load JSON |
| baseline_latency_p95_ms | 0.68 | ms | measured | fortio 1.77.0 load JSON |
| baseline_latency_p99_ms | 1.4667 | ms | measured | fortio 1.77.0 load JSON |
| baseline_latency_p999_ms | 2.1002 | ms | measured | fortio 1.77.0 load JSON |
| baseline_latency_min_ms | 0.2331 | ms | measured | fortio 1.77.0 load JSON |
| baseline_latency_mean_ms | 0.4244 | ms | measured | fortio 1.77.0 load JSON |
| baseline_latency_max_ms | 2.1336 | ms | measured | fortio 1.77.0 load JSON |
| baseline_throughput_success_rps | 49.994 | req/s | derived | fortio 1.77.0 load JSON |
| baseline_throughput_response_bytes_per_s | 3749.6 | B/s | derived | fortio 1.77.0 load JSON |
| baseline_load_duration_s | 10.001 | s | measured | fortio 1.77.0 load JSON |
| latency_delta_p50_ms | 51.6628 | ms | derived | fortio (injected run minus baseline run) |
| latency_delta_p90_ms | 52.9151 | ms | derived | fortio (injected run minus baseline run) |
| latency_delta_p99_ms | 52.3519 | ms | derived | fortio (injected run minus baseline run) |
| chaos_injected_after_s | 1.013 | s | measured | NetworkChaos status condition AllInjected (1 s poll) |

## Semantic notes

- latency injection: Chaos Mesh NetworkChaos delay 50.0 ms (jitter 0.0 ms) on all egress traffic of svc1's pods; unprefixed metrics are from the injected run, baseline_* from the run before injection
- call graph 'chain' with 2 fortio service(s); leaf services echo, inner services forward via fortio multi-proxy (-M, parallel fan-out)
- latency percentiles are fortio histogram estimates (interpolated within buckets) over all requests, including errors

## Limitations

- kind nodes are containers sharing one host kernel/VM: cross-node hops traverse virtual bridges and veths, not physical links. Absolute latency numbers are specific to this host.
- Load generator and services share host CPUs; at high QPS/concurrency the generator can be the bottleneck.

Provenance legend: measured = observed from the running system; derived = computed from requests/capacity or other measurements; simulated = produced by KWOK; unavailable = not observable here.
