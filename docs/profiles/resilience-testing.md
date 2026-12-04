# Profile: resilience-testing

Status: **experimental** (see "Validation" in `docs/engineering/evidence/agent-f-network.md`).

Deterministic, native fault injection under live traffic: at time T after the load starts, a
**named node of the call graph** fails, and KubeREP measures the error window and recovery time
from the per-request log of the load generator, correlated with Kubernetes events and with the
Endpoints/replacement-pod timeline. No extra component is installed.

| | |
|---|---|
| backend | `kind`, topology `three-node-dev` |
| scenarios | `pod-kill-recovery`, `service-outage-recovery` (runner type `resilience`) |
| faults | `pod-kill` (delete the target's pods, grace `kill_grace_s`, default 0) / `scale-to-zero` for `outage_s` then restore |
| target | `target=svcN \| entry \| leaf` (e.g. `svc1` in `chain` of 3 = the middle service) |

```bash
kuberep up resilience-testing --name res
kuberep run -e res --scenario pod-kill-recovery --smoke
kuberep run -e res --scenario pod-kill-recovery -p target=entry -p fault_at_s=10 -p duration_s=30
kuberep run -e res --scenario service-outage-recovery -p outage_s=8
kuberep down -e res -y
```

## Safety

Faults are API calls on objects that carry **both** `kuberep.dev/owned-by=kuberep` and this run's
`kuberep.dev/run=<id>` (checked before each delete/scale). Nothing outside the run's workload
objects is touched; there are no node, kernel or network faults in this profile.

## Determinism and clocks

* The fault time is `fault_at_s` after the load generator's init container is observed running
  (100 ms polling), so T is reproducible to ~0.1 s; the *actual* offset from the first request is
  reported as `fault_at_s` (measured).
* Request timestamps come from the load generator's node clock; the fault is issued from the host.
  On kind the offset between the node clock and the host clock is measured with
  `docker exec <node> date +%s.%N` (best of 5 round trips) and the fault time is shifted into the
  node clock. Offset and its uncertainty (half the round trip) are in `fault.json` and in the metric
  descriptions.

## Metrics

| metric | provenance | definition |
|---|---|---|
| `fault_at_s` | measured | fault time relative to the first request |
| `requests_failed_after_fault`, `error_codes_after_fault` | measured | from the fortio access log |
| `error_window_s` | measured | last failed minus first failed request start after the fault |
| `first_error_s` | derived | fault -> first failed request |
| `time_to_first_success_s` | derived | fault -> first success after the first failure |
| `recovery_time_s` | derived | fault -> start of the final all-success streak (must last `steady_window_s`, else `unavailable`) |
| `endpoints_empty_after_s`, `endpoints_restored_after_s`, `replacement_ready_after_s` | measured | 100 ms poll of Endpoints / pods (host clock) |
| `baseline_latency_p{50,99}_ms`, `post_recovery_latency_p{50,99}_ms` | derived | nearest-rank percentiles of successful requests before the fault / after recovery |
| all `network-research` request metrics | measured | over the whole run |

Artifacts: `fault.json` (victims, timings, clock offset, recovery analysis), `fault-timeline.csv`
(ok/failed per second relative to the fault), `access-log.jsonl` (every request), `events.jsonl`
(Killing / Scheduled / Started / ... for the replacement pod), `fortio.json`, `placement.json`.

## Limitations

* Recovery depends on image pull state, readiness probe period (1 s) and kube-proxy rule
  propagation; numbers are specific to this host and cluster.
* `recovery_time_s` uses request *start* timestamps; with `concurrency > 1`, requests from
  different connections overlap, so short success/failure interleavings are expected.
* Chaos Mesh (`PodChaos`, `NetworkChaos`) is optional and only used by `latency-injection` in the
  `network-research` profile.
