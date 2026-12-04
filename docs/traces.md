# Traces: catalog, ingestion, normalization and replay

KubeREP replays historical or synthetic traces as **trace-derived batch workloads**. A trace never
reaches the cluster directly: it is parsed by a format adapter, normalized by a documented,
parameterized procedure into the canonical `BatchWorkload` (`src/kuberep/workloads/model.py`), and
replayed by the shared `batch` scenario runner through the active scheduling stack.

```
raw file  --(bundled | `kuberep traces fetch` -> $KUBEREP_HOME/traces, sha256-pinned)-->
adapter (one per dataset format)  -> TraceRecord[]  raw columns kept + canonical units, missing = None
normalize (params + seed)         -> BatchWorkload  kind=trace-derived, checksum, provenance
batch runner                      -> workload.jsonl, workload-meta.json (provenance), metrics
```

## Catalog

Entries are `kind: Trace` (`kuberep.dev/v1alpha1`) in `src/kuberep/catalog/traces/*.yaml`; add your own
in a directory on `KUBEREP_CATALOG_PATH` (`<dir>/traces/*.yaml`, bundled files relative to the YAML).
JSON Schema: `kuberep schema Trace`.

| name | origin | dataset / version | license | rows / size | notes |
|---|---|---|---|---|---|
| `synthetic-small` | bundled | KubeREP fixture | MIT (repo) | 60 jobs, 2.5 KB | offline default of `trace-replay` |
| `alibaba-gpu-v2020-sample` | bundled | Alibaba PAI GPU v2020 `pai_task_table` | CC-BY-4.0 | 300 rows, 29 KB | unmodified excerpt, see NOTICE |
| `google-2011-sample` | bundled | Google ClusterData2011_2 `task_events` | CC-BY-4.0 | 381 events / 120 tasks, 42 KB | unmodified excerpt, see NOTICE |
| `alibaba-gpu-v2020` | remote | full `pai_task_table.tar.gz` | CC-BY-4.0 | 1.26 M rows, 35.5 MB | on demand |
| `google-2011-task-events-part0` | remote | `task_events` part 0 of 500 | CC-BY-4.0 | 450 k events, 4.1 MB | on demand |
| `alibaba-gpu-v2023-openb` | remote | Alibaba GPU v2023 OpenB pod list | repository terms (research/study); no LICENSE file | 8 k pods, 575 KB | **never bundled** |
| `azure-llm-code-2023` | remote | Azure LLM inference trace 2023 (code) | CC-BY-4.0 | 8.8 k requests, 320 KB | arrivals only: defaults required |

Each entry records: format (adapter), dataset, version, homepage, SPDX license + license URL,
`redistributable`, attribution, citation, pinned source (`file` or `url`, sha256, size, compression,
archive member, header/columns), `excerpt` (how a bundled excerpt was cut), column `schema` with units,
adapter `options`, trace-specific `normalization` defaults and documented `assumptions`.
Bundled third-party data is attributed in `src/kuberep/catalog/traces/NOTICE.md`.

```
kuberep traces list                         # license, origin, local availability
kuberep traces inspect alibaba-gpu-v2020    # schema, license, provenance, size, cache path
kuberep traces fetch alibaba-gpu-v2020      # explicit download + sha256 verification (asks unless -y)
kuberep traces normalize google-2011-sample --seed 7 -p max_jobs=20 --out wl.json   # no cluster needed
kuberep run -e sls-e --scenario trace-replay --trace google-2011-sample --seed 7 -p max_jobs=20
```

Python: `Lab.run("trace-replay", workload_source="trace", trace="google-2011-sample", seed=7)`;
`kuberep.traces.load_workload(name, params, seed)` returns the `BatchWorkload` directly.
Experiment YAML: `workload: {source: trace, trace: NAME, scenario: trace-replay, seed: 7, parameters: {...}}`.
Any `batch` scenario can replay a trace (`--trace`); for those, the scenario's `jobs` parameter becomes
`max_jobs` (recorded in `normalization.notes`).

### Downloads, cache and integrity

* Remote datasets are **never** downloaded implicitly. Loading an unfetched remote trace fails (before
  any cluster work) with the hint `kuberep traces fetch NAME`.
* Cache: `$KUBEREP_HOME/traces/<name>/<sha256[:16]>/<file>` plus `retrieval.json` (URL, sha256, size,
  UTC retrieval time). Downloads stream into `*.part`, are hashed, and are only moved into place when the
  sha256 matches the catalog pin; a size bound (catalog `size_bytes` + 5 %, hard cap 2 GiB) aborts runaway
  downloads.
* Every load re-verifies the sha256 of the bundled or cached file.
* TLS: the default trust store, `SSL_CERT_FILE`/`SSL_CERT_DIR`, plus `KUBEREP_EXTRA_CA_FILE` if set
  (TLS-intercepting proxies). A TLS failure is reported as a prerequisite error with that hint.

## Raw vs transformed

* Raw rows are never modified. Each normalized job keeps its raw columns in `job.source.raw`, the raw
  line number in `job.source.line`, the dataset id in `job.source.raw_id`, and the list of fields filled
  from defaults in `job.source.defaulted`.
* Results contain the effective workload (`workload.jsonl`) and `workload-meta.json` whose `provenance`
  holds: dataset, version, format, license, attribution, citation, raw source (URL or bundled file,
  sha256 + `sha256_verified`, size, retrieval origin/time), assumptions, `seed_effective`, the trace-time
  origin, and `normalization` (effective parameters, adapter options, per-step counts). `summary.json`
  `inputs` repeats `workload_checksum`, `seed`, `workload_source`, `trace` and the provenance.
* The canonical workload written by `kuberep traces normalize --out` can be replayed verbatim with a
  `file` workload source.

## Normalization

Parameters (scenario `trace-replay`, `-p KEY=VALUE`, `Lab.run(parameters=...)`) override the trace
entry's `normalization`, which overrides the built-in defaults. Implemented in
`src/kuberep/traces/normalize.py`; steps run in this order and every adjustment is counted in
`provenance.normalization.counts`.

| step | parameters (built-in default) | behaviour |
|---|---|---|
| 0. adapter | `trace_options` (entry `options`) | raw row -> canonical units; filters (e.g. status) counted as `filtered_*`; malformed numbers fail with the line number; schema checked against `REQUIRED_COLUMNS` |
| 1. missing / invalid | `defaults` ({}), `on_missing` (error) | see below |
| 2. order | - | stable sort by (arrival, raw line, raw id) |
| 3. window | `window_start_s` (0), `window_s` (none) | keep `origin + start <= arrival < origin + start + window` (trace seconds; origin = earliest arrival) |
| 4. sample | `max_jobs` (200, max 5000), `sample` (random) | `first` = earliest N; `stride` = every k-th; `random` = `random.Random(seed).sample`, time order preserved |
| 5. time | `compression` (1), `max_gap_s` (none), `compress_durations` (true), `min_duration_s`/`max_duration_s` (none) | `arrival = (t - first_selected) / compression`; idle gaps > `max_gap_s` shortened; durations / compression, then clipped |
| 6. resources | `cpu_scale` (1), `memory_scale` (1), `gpu_rounding` (ceil), `max_replicas` (none), `use_priority` (false) | cores -> integer millicores (non-zero never below 1m); bytes -> MiB rounded up; fractional GPUs rounded (`reject` fails); replicas clipped |

**Missing fields are never invented.** The required canonical fields are arrival, duration, CPU,
memory, GPUs and replicas. Values that are absent in the raw row, or invalid (negative duration or
resources, replicas < 1), are `None` after the adapter. Then, per field:

1. if `defaults` names the field (`duration_s`, `cpu`, `memory`, `gpus`, `replicas`, `priority`,
   `queue`), that value is used, the job lists it in `source.defaulted`, the count goes to
   `defaults_applied:<field>`, and an assumption line is added to the provenance;
2. otherwise `on_missing: error` rejects the whole load, naming the field, the number of rows and the
   first line numbers; `on_missing: skip` drops the row (`skipped_missing:<field>`, `skipped_rows`).

Arrival can never be defaulted. Catalog-level defaults are part of the entry and visible in
`kuberep traces inspect`.

**Determinism.** The workload checksum (sha256 over the canonical JSON of the jobs, including
`source`) depends only on the raw bytes (pinned sha256), the effective normalization parameters and the
seed. The seed only matters for `sample: random` when more records are eligible than `max_jobs`;
`provenance.seed_effective` says whether it did. The runner's `time_scale` (submission pacing) is not
part of the workload and does not change the checksum; `compression` does.

### Per-dataset assumptions

* **Alibaba GPU v2020 (`alibaba-gpu-v2020-task`)**: arrival = task `start_time` (launch time - the
  original queueing delay is excluded); duration = `end_time - start_time`; `plan_cpu/100` cores;
  `plan_mem` read as GiB (README says "GB", values are k/1024); `plan_gpu/100` GPUs (fractional =
  GPU sharing, rounded); replicas = `inst_num`; only `Terminated` tasks by default; empty `plan_gpu`
  -> explicit default 0 (CPU-only task). The full table's earliest task is an outlier, so its default
  window starts at t = 2,000,000 s (same region as the bundled sample). `gpu_type` is kept in
  `source.gpu_model`, not turned into a node selector.
* **Google 2011 (`google-2011-task-events`)**: event log aggregated per task; arrival = last SUBMIT
  (time > 0) before the first SCHEDULE that ends in FINISH; duration = FINISH - SCHEDULE; tasks without
  FINISH in the file are dropped (`incomplete_tasks`). Times are microseconds (format document); part 0
  starting at ~600 s matches the documented 600 s offset. CPU/memory are normalized to the largest
  machine; the reference machine (1.0 = 32 cores, 128 GiB) is an **illustrative assumption**
  (`trace_options`) because the dataset does not publish it. No GPUs in this trace: explicit default 0.
* **Alibaba GPU v2023 (`alibaba-gpu-v2023-pod`)**: arrival = `creation_time`; duration =
  `deletion_time - scheduled_time` (never-scheduled pods skipped); GPU sharing (`gpu_milli < 1000`)
  rounded. Redistribution unclear -> remote only.
* **Azure LLM inference (`azure-llm-inference`)**: only arrivals exist. CPU, memory, GPUs and duration
  must be supplied as `defaults`, otherwise the load is rejected.

## Adding a trace or a format

1. **New trace of an existing format**: add a `kind: Trace` YAML entry (pin `sha256` of the exact file,
   set `license`, `attribution`, `redistributable`, `schema`, `assumptions`). Bundle a file only if the
   license permits it, keep it < 100 KB, copy rows unmodified, describe the cut in `excerpt`, and add it
   to `NOTICE.md`. `kuberep catalog validate` checks adapters, options and bundled checksums.
2. **New format**: subclass `kuberep.traces.adapters.TraceAdapter`:

   ```python
   from kuberep.traces import TraceAdapter, TraceRecord, register_adapter
   from kuberep.traces.records import num

   @register_adapter
   class MyFormat(TraceAdapter):
       FORMAT = "my-format"
       DESCRIPTION = "..."
       REQUIRED_COLUMNS = ("submit", "runtime", "cores")
       PROVIDES = ("arrival_s", "duration_s", "cpu_cores", "replicas")
       OPTIONS = {"unit": "time unit of 'submit'"}

       def records(self, rows, stats):
           for line, row in rows:
               yield TraceRecord(row=line, raw_id=row["id"], arrival_s=num(row["submit"]),
                                 duration_s=num(row["runtime"]), cpu_cores=num(row["cores"]),
                                 replicas=1, raw=dict(row))   # leave unknown fields None
   ```

   Rules: convert units only (seconds, cores, bytes, GPU devices); leave unknown fields `None`; count
   filtered rows in `stats`; keep the raw row. External packages register adapters through the
   `kuberep.trace_adapters` entry-point group.

## SimKube and kube-burner

* **SimKube** is not integrated as a runtime: its images are linux/amd64 only and it requires
  cert-manager and the Prometheus operator (`docs/research/integration-facts.md` §f). A native reader
  for its msgpack `.sktrace` format (MIT example traces exist upstream) is **deferred**: it would add a
  `msgpack` dependency, and `.sktrace` records Kubernetes object events rather than job arrivals with
  resources, so it maps to the API-object workload concept, not to `BatchWorkload`. KubeREP does not
  submit contributions to SimKube (its contribution policy excludes LLM-generated code).
* **kube-burner** (chosen over ClusterLoader2 for API churn) is not part of this trace work; an
  optional `churn` scenario type is reserved in the configuration schema.
