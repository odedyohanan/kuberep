# Evidence — Agent E (workload and trace engineering)

Date: 2026-12-04. Host: macOS arm64, Docker Desktop (shared), kwokctl v0.8.0, Python 3.11 venv.
Environment: `KUBEREP_HOME=$PWD/.kuberep`, `KUBEREP_EXTRA_CA_FILE=<extra CA bundle>`. Local paths are
abbreviated as `<scratch>`. Everything below was actually run; outputs are trimmed, not edited.

## 1. Licenses and upstream pins (verified by download)

| item | check | result |
|---|---|---|
| Alibaba `cluster-trace-gpu-v2020/LICENSE` @ `3858992c` | `curl ... \| head` | "Attribution 4.0 International" (CC BY 4.0) |
| Google `cluster-data` README "License" | `curl ... \| grep -A8 License` | "made available under the CC-BY license" |
| Azure `AzurePublicDataset/LICENSE` @ `77ed9f00` | `curl ... \| head` | "Attribution 4.0 International" |
| Alibaba `pai_task_table.tar.gz` | `shasum -a 256` | `cd1d6dc3…ac40e5` = checksum published in the dataset README |
| Google `task_events/part-00000-of-00500.csv.gz` | `shasum -a 256` vs bucket `SHA256SUM` | `eae977d5…e10f18`, identical |
| Alibaba v2023 `openb_pod_list_default.csv` | sha256 | `1ee7ed79…3834a8`; no LICENSE in subdir → remote only |
| Azure `AzureLLMInferenceTrace_code.csv` | sha256 | `54e9a6d2…77fb6` |

Google 2011 time unit: the bundled sample's first SUBMIT times are 604–2234 s after conversion from µs,
consistent with the documented 600 s offset; part 0's last event is at 5611 s (29 days / 500 parts ≈ 83 min).

## 2. Catalog and offline normalization

```
$ kuberep traces list
NAME                           LICENSE      ORIGIN   LOCAL        SIZE  DESCRIPTION
alibaba-gpu-v2020              CC-BY-4.0    remote   no       35514117  Full Alibaba PAI GPU v2020 task table ...
alibaba-gpu-v2020-sample       CC-BY-4.0    bundled  yes         28897  300 real task rows ...
alibaba-gpu-v2023-openb        LicenseRef-~ remote   no         575468  ...
azure-llm-code-2023            CC-BY-4.0    remote   no         320117  ...
google-2011-sample             CC-BY-4.0    bundled  yes         41981  120 complete tasks (381 events) ...
google-2011-task-events-part0  CC-BY-4.0    remote   no        4139742  ...
synthetic-small                MIT          bundled  yes          2552  60 synthetic jobs ...

$ kuberep traces normalize azure-llm-code-2023          # before fetch
error: trace 'azure-llm-code-2023' is a remote dataset (320117 bytes) and is not in the local cache;
KubeREP never downloads datasets implicitly
  hint: kuberep traces fetch azure-llm-code-2023          (exit 2)
```

Determinism (Python, `load_workload(name, {}, seed)`):

```
synthetic-small          seed 1 df895d7f8ade  seed 1 df895d7f8ade  seed 2 df895d7f8ade   (sample=first: seed ineffective)
alibaba-gpu-v2020-sample seed 1 1a3786237648  seed 1 1a3786237648  seed 2 b2d93c1187d4   (seed_effective: true)
google-2011-sample       seed 1 3dec18823b70  seed 1 3dec18823b70  seed 2 3dec18823b70   (120 <= max_jobs: no sampling)
```

Alibaba sample counts (`provenance.normalization.counts`): `rows_read 300, records_parsed 300,
defaults_applied:gpus 44` (empty `plan_gpu`), `durations_clipped_to_max 43, gpus_rounded_ceil 3,
replicas_clipped 7, selected 50`.

## 3. Explicit fetch (Python TLS) and full-dataset normalization

```
$ kuberep traces fetch azure-llm-code-2023 -y                 # ok without extra CA
$ kuberep traces fetch google-2011-task-events-part0 -y      # 4139742 bytes, verified
$ kuberep traces fetch alibaba-gpu-v2023-openb -y            # 575468 bytes, verified
$ kuberep traces fetch alibaba-gpu-v2020 -y
error: TLS error fetching https://aliopentrace.oss-cn-beijing.aliyuncs.com/...: CERTIFICATE_VERIFY_FAILED ...
  hint: behind a TLS-intercepting proxy set SSL_CERT_FILE or KUBEREP_EXTRA_CA_FILE ...
$ SSL_CERT_FILE=<extra CA bundle> kuberep traces fetch alibaba-gpu-v2020 -y      # 35514117 bytes, verified
$ KUBEREP_EXTRA_CA_FILE=<extra CA bundle> kuberep traces fetch alibaba-gpu-v2020 -y --force   # verified
```

Cache: `.kuberep/traces/<name>/<sha256[:16]>/{<file>,retrieval.json}`.

```
$ kuberep traces normalize azure-llm-code-2023
error: ... missing or invalid required fields (cpu: 8819 row(s), first at line(s) [2, 3, 4, 5, 6]; duration_s: ...; gpus: ...; memory: ...)
$ kuberep traces normalize azure-llm-code-2023 -p 'defaults={duration_s: 5, cpu: 500m, memory: 1Gi, gpus: 0}' -p max_jobs=20
checksum 86858951e7fd..., 20 jobs; assumptions: "cpu: missing in 8819 parsed record(s) (20 of the 20 replayed jobs);
filled with explicit default '500m'" (one line per defaulted field)

$ time kuberep traces normalize alibaba-gpu-v2020 --seed 1 --json       # 1,261,050 rows, real 8.2 s
cc607f23783c255b {'jobs': 200, 'pods': 296, 'gpus_requested': 255, 'span_s': 59.633}
counts: filtered_status:Failed 256762, filtered_status:Running 115501, filtered_status:Waiting 3714,
        records_parsed 885073, in_window 614, selected 200, gpus_rounded_ceil 59, replicas_clipped 24
$ kuberep traces normalize google-2011-task-events-part0 --seed 1      # real 2.1 s
6bcbe59d2b8022c9 200 jobs; tasks_seen 190926, incomplete_tasks 147775, skipped_missing:arrival_s 4804
$ kuberep traces normalize alibaba-gpu-v2023-openb --seed 1            # real 0.7 s
6d9da16135b482c6 200 jobs, span 315 s; skipped_missing:duration_s 897, gpus_rounded_ceil 68
```

## 4. Replay on a real KWOK environment (Acceptance G)

First attempt failed for an infrastructure reason, fixed in `backends/kwok.py` (commit `aacdc60`):
kwokctl chose host port 32766 for the apiserver, already published by an unrelated container
(`docker ps` showed `0.0.0.0:32766->6443`), so the apiserver restarted forever ("no default routes
found"); the failure path then ran `kwokctl delete cluster --kubeconfig ""`, which kwokctl 0.8.0 rejects
with `"err":"empty path"`, orphaning the containers (removed by hand: `docker rm -f kwok-kuberep-sls-e-*`).

```
$ kuberep up scheduler-large-scale --name sls-e -t fleet.count=10
status: ready, stack: default, nodes: {total: 10, virtual: 10}, kubernetes_server: v1.36.1   (11.6 s)

$ kuberep run -e sls-e --scenario trace-replay --trace google-2011-sample --seed 11 \
    -p max_jobs=12 -p compression=40 -p max_duration_s=8 -p stall_s=20 --results <scratch>/results --json
run 1: succeeded 453a47eb460c123c503190cee3532d88528e45f12b3558f8623c180c01e57507 seed 11 trace
       {'jobs': 12, 'pods': 12, 'gpus_requested': 0, 'span_s': 1.063}  jobs_pending_at_end 0
run 2: succeeded 453a47eb460c123c503190cee3532d88528e45f12b3558f8623c180c01e57507 seed 11 trace
       {'jobs': 12, 'pods': 12, 'gpus_requested': 0, 'span_s': 1.063}  jobs_pending_at_end 0
$ cmp run1/workload.jsonl run2/workload.jsonl          -> identical (sha256 efd80478ce43...)
$ cmp run1/workload-meta.json run2/workload-meta.json  -> identical
workload-meta: kind trace-derived, license CC-BY-4.0, raw sha256 64500e6a..., sha256_verified true,
               retrieval_origin bundled, seed_effective true, counts {rows_read 381, records_parsed 120, selected 12, ...}
```

Measured metrics differ between runs, as expected (e.g. pod_scheduling_latency p95 0.0333 s vs 0.0415 s);
only inputs are claimed reproducible.

Experiment YAML with `workload.source: trace` (`trace: synthetic-small`, seed 3, max_jobs 15):

```
$ kuberep validate exp.yaml   -> ok, effective trace synthetic-small
$ kuberep run exp.yaml        -> succeeded, workload_source trace, checksum 07e5c11a29eadd77, 15 jobs / 8 GPUs
   jobs_pending_at_end 5; note "stalled: no pod state change for 15s with 5 job(s) not completed"
```

The 5 pending jobs are the fixture's GPU jobs: the `large-virtual-fleet` topology has no GPUs, so they are
correctly unschedulable (they are reported, not dropped).

```
$ kuberep down -e sls-e -y          -> environment 'sls-e' destroyed (no containers/network left)
$ pytest -m integration tests/integration/test_trace_replay.py -q
1 passed in 55.71s                  (creates and always destroys env trace-it-e)
```

## 5. Unit tests and lint

```
$ pytest -q                    -> 39 passed, 1 deselected
$ ruff check src tests         -> 11 findings, all pre-existing on main (backends/__init__, base, cli.py:94/196,
                                  compare, config UP042, lab.py:182, scheduling/base, state, topology); none in
                                  files or lines added by this work
```

## Not done / deferred

* SimKube `.sktrace` reader: deferred (needs `msgpack`; object-event traces map to the API-object workload,
  not `BatchWorkload`). See docs/traces.md.
* kube-burner `churn` runner: not implemented (kube-burner is not installed here; trace work prioritized).
