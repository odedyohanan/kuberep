# Evidence: Agent F - networking, resilience, fault injection

Date: 2026-12-04. Host: macOS arm64, Colima VM (8 CPU / 16 GB, kernel 6.8, containerd in kind nodes),
kind v0.33.0, `kindest/node:v1.37.0`, Python 3.11. The Docker VM was shared with other agents'
clusters during all runs. All commands used `KUBEREP_HOME=$PWD/.kuberep` and
`KUBEREP_EXTRA_CA_FILE` (TLS-intercepting proxy). Only clusters named `kuberep-*-f*` were created.

## 1. Tool facts verified locally (docker, before any cluster)

| fact | how |
|---|---|
| `fortio/fortio:1.77.0` is arm64, ~6.6 MB, **no shell** (`/bin/sh` absent) | `docker image inspect`, `docker run --entrypoint /bin/sh` |
| `load -json -`: JSON on stdout, human summary on stderr | ran load against a local fortio server |
| `-access-log-file F -access-log-format json` writes one line per request: `latency` (s), `timestamp` (ns epoch), `ok`, `details` (status code) | ran load with `?status=503:20` |
| `-M "8090 http://a:8080 http://b:8080"` = multi-proxy: path+query mirrored, parallel fan-out, bodies concatenated, 503 propagated | 2-hop chain and 2-way fan-out in a docker network |
| port **8081 is fortio's https-redirect server** by default (a `-M` on 8081 returned 303) -> use 8090 and `-redirect-port disabled` | observed 303 |
| default histogram resolution is 1 ms; sub-ms percentiles were interpolated garbage (p50 0.54 ms > mean 0.20 ms) -> `-r 0.0001` | first in-cluster run |

Consequence: the load Job writes JSON/access log to an emptyDir and a `busybox:1.37.0` container
`cat`s them with a marker line; the parser additionally survives stderr lines interleaved into
pretty-printed JSON (unit tests use real captured fortio 1.77.0 output in `tests/fixtures/`).

## 2. Environment blocker: inotify instances on the shared VM

`kuberep up network-research --name net-f` (3 nodes) failed twice:

```
error: command failed (exit 1): kubectl ... label node kuberep-net-f-worker ...
Error from server (NotFound): nodes "kuberep-net-f-worker" not found          # 1st attempt (fixed, see 5)
error: timed out after 180s waiting for 3 kind node(s) to register              # 2nd attempt
```

Root cause (kube-proxy log on the worker that did register):

```
"command failed" err="failed complete: fsnotify watcher init: too many open files"
```

`fs.inotify.max_user_instances = 128` in the VM; a read-only probe (privileged busybox, count of
`anon_inode:inotify` fds of uid 0 processes) showed 88-143 instances in use by the other agents'
clusters most of the time. This is the documented kind known issue; the fix is raising the VM
sysctl, which is a shared-host system setting and was **not** changed (needs the owner's consent).
Work-around used: create the environment when the budget dips, with the **single-node** variant of
the profile (`-t worker-a.count=0 -t worker-b.count=0`). Even then kube-proxy and the Chaos Mesh
controller crash-looped on the same error until a retry happened to find free instances.
KubeREP now detects this (`check_data_plane`: kube-proxy and CoreDNS must be Ready, else a clear
error with the hint) instead of failing with DNS timeouts inside the load generator.

## 3. Runs (single-node `network-research`, env `net-f`)

```bash
kuberep up network-research --name net-f -t worker-a.count=0 -t worker-b.count=0
kuberep run -e net-f --scenario client-server --smoke                       # 50 qps, c=2, 5 s
kuberep run -e net-f --scenario client-server -p qps=200 -p duration_s=20
kuberep run -e net-f --scenario microservice-chain --smoke                  # 3 services
kuberep run -e net-f --scenario microservice-fanout --smoke                 # 1 entry + 2 leaves
kuberep run -e net-f --scenario pod-kill-recovery --smoke                   # chain of 2, kill leaf at T=4 s
kuberep run -e net-f --scenario service-outage-recovery --smoke             # scale svc1 to 0 for 4 s
kuberep component install chaos-mesh -e net-f
kuberep run -e net-f --scenario latency-injection --smoke                   # 30 ms delay on leaf
kuberep run -e net-f --scenario latency-injection -p duration_s=10 -p inject_delay_ms=50
kuberep down -e net-f -y
```

| scenario | requests | failed | actual rps | p50 ms | p99 ms | max ms |
|---|---|---|---|---|---|---|
| client-server (200 qps, 20 s, after `-r` fix) | 4000 | 0 | 199.99 | 0.168 | 0.588 | 2.22 |
| microservice-chain (3 svc, 50 qps) | 250 | 0 | 49.99 | 0.542 | 1.567 | - |
| microservice-fanout (1+2 svc, 50 qps) | 250 | 0 | 49.99 | 0.425 | 0.875 | - |

All request/latency metrics `measured` (fortio JSON). Placement recorded: all hops `same-node`
(single node), `hops_cross_node=0`.

Resilience (`fault_at_s` measured relative to the first request; clock offset node-host measured
+0.021 s +/- 0.021 s via `docker exec date`):

| scenario | fault | failed after fault (codes) | error window | endpoints empty / restored | replacement Ready | recovery_time_s |
|---|---|---|---|---|---|---|
| pod-kill-recovery | delete leaf pod (grace 0) at 4.12 s | 16 (`503`x12 from the proxy, `-1`x4 = 1 s timeouts) | 1.13 s | 0.004 s / 1.093 s | 1.093 s | 2.14 s |
| service-outage-recovery | scale svc1 to 0 for 4 s at 4.04 s | 24 (`503`x12, `-1`x12) | 5.06 s | 0.111 s / 5.131 s | 5.131 s | 6.07 s |

`recovery_time_s` > replacement Ready because requests already in flight to the dead endpoint ran
into the 1 s client timeout (with concurrency 2, both connections were blocked); this is visible in
`fault-timeline.csv` (0 ok / 8 failed in the two seconds after the fault, then a catch-up burst).

Latency injection (Chaos Mesh NetworkChaos `delay` on the leaf's egress, chain of 2):

| run | baseline p50 / p99 ms | injected p50 / p99 ms | delta p50 / p90 / p99 ms | AllInjected after |
|---|---|---|---|---|
| 30 ms smoke | 0.556 / 150.0 (2 socket errors in baseline) | 31.12 / 31.86 | +30.56 / +27.22 / -118.1 | 1.006 s |
| 50 ms, 10 s | 0.378 / 1.467 (0 errors) | 52.04 / 53.82 | +51.66 / +52.92 / +52.35 | 1.013 s |

The first smoke run's baseline contained 2 failed requests (1 s timeouts, right after the
controller had been crash-looping); reported as measured, not hidden - it is why delta p99 is
negative there. The second run is clean. The representative artifact directory is kept in
`examples/results/20261204-103117-latency-injection-62f6f3/` (command paths made relative).

Cleanup: after every run `kubectl get networkchaos,all,cm -n kuberep-workloads -l kuberep.dev/run -o name`
returned nothing.

## 4. Acceptance F integration test

```bash
KUBEREP_IT_NET_ENV=net-it-f KUBEREP_IT_NET_SINGLE_NODE=1 pytest -m integration tests/integration/test_network.py -v
test_client_server_real_requests PASSED
test_chain_cross_node SKIPPED (cross-node placement needs two schedulable nodes)
test_pod_kill_recovery PASSED
2 passed, 1 skipped in 68.89s
```

Covers: real container environment, >= 2 communicating components, real requests, measured success
and latency, artifacts, cleanup verified (no run-labelled jobs/deployments/services/pods/configmaps
remain), environment destroyed. The 3-node variant (cross-node) is the default of the test; see
section 6 for its status.

`kuberep run` of a network scenario on a KWOK environment is rejected before anything runs
(`CapabilityError: scenario 'client-server' requires ['real-containers', 'real-network'], which
backend 'kwok' does not provide`) - unit tests `test_network_scenario_rejected_on_kwok` and
`test_cli_run_on_kwok_env_is_rejected`.

## 5. Fixes outside the network area

* `backends/kind.py`: wait (<= 180 s) for all expected Node objects before labelling - worker nodes
  registered up to ~2 min after `kind create` returned on the loaded VM.
* `config.py`: scenario type `resilience` added to `ScenarioSpec.type`.

## 6. Footprint and status

| configuration | memory (docker stats, node containers) | `up` time |
|---|---|---|
| single node, idle after runs | 610 MiB | ~60 s incl. waiting for kube-proxy |
| single node + Chaos Mesh (controller + daemon), after runs | 990 MiB | Chaos Mesh install 16.5 s (first), excluding crash-loop retries |
| three-node-dev | not measured: could not be created (section 2) unless noted below | - |

Status: `network-research` and `resilience-testing` stay **experimental**: all scenarios except
`cross-node` were validated on the single-node variant; the 3-node default topology and
cross-node placement are unit-tested only. `chaos-mesh` component: **experimental**, validated
install + NetworkChaos delay changes measured latency (+51.7 ms p50 for a 50 ms delay) on kind /
containerd / arm64 / Colima; sch_netem present (`tc qdisc add dev lo root netem delay 1ms` in a
throwaway netns on the kind node: rc=0).

## 7. Containerlab (paper evaluation only)

Decision: **deferred**, not integrated. BSD-3-Clause, v0.83.0; Linux-only binaries (no darwin),
so on macOS it must run inside the container VM with privileged access to the VM's network
namespaces; most network-OS images are amd64-only; it would add a second topology system next to
kind. It is valuable for router/NOS topologies and multi-cluster wiring, which none of the current
profiles need. Pod-to-pod latency/loss experiments are covered by Chaos Mesh NetworkChaos on kind.
