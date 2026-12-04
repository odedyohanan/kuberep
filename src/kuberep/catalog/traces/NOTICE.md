# Third-party data notices — bundled trace excerpts

Files in `data/` that are derived from third-party datasets are redistributed under the licenses
below. Rows are copied **unmodified** (byte-for-byte lines, original order); only a subset of rows
is included. The selection procedure is recorded in each catalog entry's `spec.excerpt`
(`traces.yaml`) and repeated here. Licenses were checked on 2026-12-04; this is an engineering
record, not legal advice.

## `data/alibaba-gpu-v2020-pai-task-sample.csv`

- Dataset: Alibaba cluster-trace-gpu-v2020 (PAI), table `pai_task_table`
- Source: `https://aliopentrace.oss-cn-beijing.aliyuncs.com/v2020GPUTraces/pai_task_table.tar.gz`
  (sha256 `cd1d6dc3215d2a8607ccf6b6dd952b5db776df86926c73259fea7c1499ac40e5`, the checksum published
  in the dataset README); member `pai_task_table.csv`
- License: Creative Commons Attribution 4.0 International (CC BY 4.0) — `LICENSE` file in
  `https://github.com/alibaba/clusterdata/tree/3858992ca41bf92082e6d6522ddf0bebd14e838b/cluster-trace-gpu-v2020`
- Attribution: Alibaba PAI GPU cluster trace v2020, © Alibaba Group, CC BY 4.0
  (https://creativecommons.org/licenses/by/4.0/).
- Citation requested by the dataset: Qizhen Weng, Wencong Xiao, Yinghao Yu, Wei Wang, Cheng Wang,
  Jian He, Yong Li, Liping Zhang, Wei Lin, Yu Ding. "MLaaS in the Wild: Workload Analysis and
  Scheduling in Large-Scale Heterogeneous GPU Clusters". USENIX NSDI 2022.
- Changes: subset only — the first 300 rows with `status=Terminated`, non-empty `start_time` and
  `end_time`, and `start_time >= 2000000`, ordered by (`start_time`, `job_name`, `task_name`);
  written in original file order. No values altered. No header row (as upstream).
- sha256 of the bundled file: `00ec202dcffd41759d0bebd2bef6a89dd97cb884d6adb866da3fddb8775a3f83`

## `data/google-2011-task-events-sample.csv`

- Dataset: Google cluster-usage traces, ClusterData2011_2, table `task_events`
- Source: `https://commondatastorage.googleapis.com/clusterdata-2011-2/task_events/part-00000-of-00500.csv.gz`
  (sha256 `eae977d521bc6ed5d8deef56f1e06009d41844d4eb9a7e308e610d68e1b10f18`, matches the bucket's
  `SHA256SUM` file)
- License: CC BY 4.0 — "License" section of `https://github.com/google/cluster-data` README
  ("The data and trace documentation are made available under the CC-BY license").
- Attribution: Google cluster-usage traces (ClusterData2011_2), © Google LLC, CC BY 4.0
  (https://creativecommons.org/licenses/by/4.0/).
- Citation: Charles Reiss, John Wilkes, Joseph L. Hellerstein. "Google cluster-usage traces: format +
  schema". Google Inc., 2011.
- Changes: subset only — all event rows of the first 120 tasks (ordered by first SUBMIT time > 0,
  job ID, task index) that have SUBMIT (time > 0), SCHEDULE and FINISH events in part 0; written in
  original file order. No values altered (the `user` column is the dataset's own hash).
- sha256 of the bundled file: `64500e6a3e527561b52afbf5c61814e7fae1652992545a2a47c798e93f844ad4`

## `data/synthetic-jobs.csv`

Generated for KubeREP (seeded stdlib `random`, seed 20261204); not derived from any third-party data.
Covered by the repository license.

## Not bundled (download on demand only)

| Catalog entry | Why not bundled |
|---|---|
| `alibaba-gpu-v2020` | full table (35.5 MB); license permits it, size does not |
| `google-2011-task-events-part0` | 4.1 MB; license permits it, size does not |
| `azure-llm-code-2023` | 320 KB, CC BY 4.0 (Azure Public Dataset `LICENSE`); kept remote to keep the package small |
| `alibaba-gpu-v2023-openb` | no LICENSE file for `cluster-trace-gpu-v2023`; repository README restricts use to research/study — redistribution unclear |
