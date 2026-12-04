"""Trace adapters: one per dataset *format*. An adapter maps raw rows to ``TraceRecord`` in canonical
units and nothing else - no defaults, no sampling, no time scaling (that is ``normalize.py``).

Adding a format: subclass ``TraceAdapter``, set ``FORMAT``/``DESCRIPTION``/``REQUIRED_COLUMNS``,
implement ``records()`` and decorate with ``@register_adapter``. Third-party packages can register
adapters through the ``kuberep.trace_adapters`` entry-point group (value: the adapter class).
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable, Iterator
from datetime import datetime, timezone
from typing import Any, ClassVar

from ..errors import ConfigError
from .records import TraceRecord, num

GIB = 1024**3
MIB = 1024**2


class TraceAdapter:
    FORMAT: ClassVar[str]
    DESCRIPTION: ClassVar[str] = ""
    REQUIRED_COLUMNS: ClassVar[tuple[str, ...]] = ()
    # canonical fields this format can provide (others are always missing -> need explicit defaults)
    PROVIDES: ClassVar[tuple[str, ...]] = ()
    OPTIONS: ClassVar[dict[str, str]] = {}  # option name -> description

    def __init__(self, options: dict[str, Any] | None = None) -> None:
        self.options = dict(options or {})
        unknown = set(self.options) - set(self.OPTIONS)
        if unknown:
            raise ConfigError(f"trace format '{self.FORMAT}' has no option(s) {sorted(unknown)}",
                              hint=f"valid options: {', '.join(sorted(self.OPTIONS)) or '(none)'}")

    def check_columns(self, row: dict[str, Any], line: int) -> None:
        missing = [c for c in self.REQUIRED_COLUMNS if c not in row]
        if missing:
            raise ConfigError(f"trace schema mismatch at line {line}: format '{self.FORMAT}' needs columns "
                              f"{list(self.REQUIRED_COLUMNS)}; missing {missing}")

    def records(self, rows: Iterable[tuple[int, dict[str, Any]]], stats: Counter) -> Iterator[TraceRecord]:
        raise NotImplementedError

    def parse(self, rows: Iterable[tuple[int, dict[str, Any]]], stats: Counter) -> Iterator[TraceRecord]:
        """Schema check on the first row, then delegate; malformed cells raise with the line number."""
        checked = False

        def guarded() -> Iterator[tuple[int, dict[str, Any]]]:
            nonlocal checked
            for line, row in rows:
                if not checked:
                    self.check_columns(row, line)
                    checked = True
                stats["rows_read"] += 1
                yield line, row

        try:
            yield from self.records(guarded(), stats)
        except ValueError as exc:
            raise ConfigError(f"trace format '{self.FORMAT}': malformed value: {exc}") from exc


ADAPTERS: dict[str, type[TraceAdapter]] = {}
_plugins_loaded = False


def register_adapter(cls: type[TraceAdapter]) -> type[TraceAdapter]:
    ADAPTERS[cls.FORMAT] = cls
    return cls


def get_adapter(fmt: str, options: dict[str, Any] | None = None) -> TraceAdapter:
    global _plugins_loaded
    if fmt not in ADAPTERS and not _plugins_loaded:
        _plugins_loaded = True
        from importlib.metadata import entry_points

        for ep in entry_points(group="kuberep.trace_adapters"):
            register_adapter(ep.load())
    if fmt not in ADAPTERS:
        raise ConfigError(f"unknown trace format '{fmt}'", hint=f"available: {', '.join(sorted(ADAPTERS))}")
    return ADAPTERS[fmt](options)


def _cell(row: dict[str, Any], key: str) -> Any:
    v = row.get(key)
    return None if v is None or (isinstance(v, str) and v.strip() == "") else v


def _row_num(line: int, row: dict[str, Any], key: str) -> float | None:
    try:
        return num(row.get(key))
    except ValueError:
        raise ValueError(f"line {line}, column '{key}': {row.get(key)!r} is not a number") from None


# --------------------------------------------------------------------------- kuberep native format


@register_adapter
class KubeRepJobs(TraceAdapter):
    """KubeREP's own simple job-arrival format (CSV with header, or JSON-lines with the same keys)."""

    FORMAT = "kuberep-jobs"
    DESCRIPTION = ("one row per job: id, submit_s, duration_s, cpu (quantity), memory (quantity), gpus, "
                   "replicas [, priority, queue, class]")
    REQUIRED_COLUMNS = ("id", "submit_s", "duration_s", "cpu", "memory", "gpus", "replicas")
    PROVIDES = ("arrival_s", "duration_s", "cpu_cores", "memory_bytes", "gpus", "replicas", "priority",
                "queue", "workload_class")

    def records(self, rows, stats):
        from kubernetes.utils.quantity import parse_quantity

        for line, row in rows:
            def qty(key: str, _line: int = line, _row: dict = row) -> float | None:
                v = _cell(_row, key)
                if v is None:
                    return None
                try:
                    return float(parse_quantity(str(v).strip()))
                except ValueError:
                    raise ValueError(f"line {_line}, column '{key}': {v!r} is not a Kubernetes quantity") from None

            replicas = _row_num(line, row, "replicas")
            prio = _row_num(line, row, "priority") if "priority" in row else None
            yield TraceRecord(
                row=line, raw_id=str(row.get("id") or f"line-{line}"),
                arrival_s=_row_num(line, row, "submit_s"), duration_s=_row_num(line, row, "duration_s"),
                cpu_cores=qty("cpu"), memory_bytes=qty("memory"), gpus=_row_num(line, row, "gpus"),
                replicas=int(replicas) if replicas is not None else None,
                priority=int(prio) if prio is not None else None,
                queue=_cell(row, "queue"), workload_class=_cell(row, "class"), raw=dict(row),
            )


# --------------------------------------------------------------------------- Alibaba PAI GPU v2020


@register_adapter
class AlibabaGpuV2020Task(TraceAdapter):
    """Alibaba cluster-trace-gpu-v2020 ``pai_task_table`` (headerless CSV).

    Mapping (README of the dataset): arrival = start_time [s] (task *launch* time - the original
    queueing delay is therefore not part of the arrival); duration = end_time - start_time;
    cpu = plan_cpu / 100 (600 = 6 cores); memory = plan_mem GiB; gpus = plan_gpu / 100 (50 = half a
    GPU, rounded later by policy); replicas = inst_num; class = task_name; gpu_model = gpu_type.
    """

    FORMAT = "alibaba-gpu-v2020-task"
    DESCRIPTION = "Alibaba PAI GPU cluster trace v2020, pai_task_table (one row per task)"
    REQUIRED_COLUMNS = ("job_name", "task_name", "inst_num", "status", "start_time", "end_time", "plan_cpu",
                        "plan_mem", "plan_gpu", "gpu_type")
    PROVIDES = ("arrival_s", "duration_s", "cpu_cores", "memory_bytes", "gpus", "replicas", "workload_class")
    OPTIONS = {"include_status": "task statuses to keep (default [Terminated]); others are filtered and counted"}

    def records(self, rows, stats):
        keep = set(self.options.get("include_status", ["Terminated"]))
        for line, row in rows:
            status = str(row.get("status", "")).strip()
            if status not in keep:
                stats[f"filtered_status:{status or '(empty)'}"] += 1
                continue
            start, end = _row_num(line, row, "start_time"), _row_num(line, row, "end_time")
            cpu, mem, gpu = (_row_num(line, row, k) for k in ("plan_cpu", "plan_mem", "plan_gpu"))
            inst = _row_num(line, row, "inst_num")
            yield TraceRecord(
                row=line, raw_id=f"{row.get('job_name')}/{row.get('task_name')}",
                arrival_s=start,
                duration_s=(end - start) if start is not None and end is not None else None,
                cpu_cores=cpu / 100.0 if cpu is not None else None,
                memory_bytes=mem * GIB if mem is not None else None,
                gpus=gpu / 100.0 if gpu is not None else None,
                replicas=int(inst) if inst is not None else None,
                workload_class=_cell(row, "task_name"), gpu_model=_cell(row, "gpu_type"), raw=dict(row),
            )


# --------------------------------------------------------------------------- Alibaba GPU v2023 (openb)


@register_adapter
class AlibabaGpuV2023Pod(TraceAdapter):
    """Alibaba cluster-trace-gpu-v2023 ``openb_pod_list_*.csv`` (header row).

    arrival = creation_time [s]; duration = deletion_time - scheduled_time (missing when the pod
    was never scheduled); cpu = cpu_milli/1000; memory = memory_mib MiB; gpus = num_gpu when
    gpu_milli = 1000, else num_gpu * gpu_milli/1000 (GPU *sharing*; rounded later by policy - Kubernetes
    extended resources are integers); class = qos; gpu_model = gpu_spec.
    """

    FORMAT = "alibaba-gpu-v2023-pod"
    DESCRIPTION = "Alibaba GPU cluster trace v2023 (OpenB pod list)"
    REQUIRED_COLUMNS = ("name", "cpu_milli", "memory_mib", "num_gpu", "gpu_milli", "gpu_spec", "qos",
                        "pod_phase", "creation_time", "deletion_time", "scheduled_time")
    PROVIDES = ("arrival_s", "duration_s", "cpu_cores", "memory_bytes", "gpus", "replicas", "workload_class")
    OPTIONS = {"include_phase": "pod phases to keep (default: all)"}

    def records(self, rows, stats):
        keep = self.options.get("include_phase")
        for line, row in rows:
            phase = str(row.get("pod_phase", "")).strip()
            if keep is not None and phase not in keep:
                stats[f"filtered_phase:{phase or '(empty)'}"] += 1
                continue
            created, deleted, sched = (_row_num(line, row, k) for k in
                                       ("creation_time", "deletion_time", "scheduled_time"))
            n, milli = _row_num(line, row, "num_gpu"), _row_num(line, row, "gpu_milli")
            gpus = None
            if n is not None:
                gpus = n if n == 0 or milli is None or milli >= 1000 else n * milli / 1000.0
            cpu, mem = _row_num(line, row, "cpu_milli"), _row_num(line, row, "memory_mib")
            yield TraceRecord(
                row=line, raw_id=str(row.get("name")),
                arrival_s=created,
                duration_s=(deleted - sched) if deleted is not None and sched is not None else None,
                cpu_cores=cpu / 1000.0 if cpu is not None else None,
                memory_bytes=mem * MIB if mem is not None else None,
                gpus=gpus, replicas=1, workload_class=_cell(row, "qos"), gpu_model=_cell(row, "gpu_spec"),
                raw=dict(row),
            )


# --------------------------------------------------------------------------- Google cluster-data 2011


@register_adapter
class Google2011TaskEvents(TraceAdapter):
    """Google cluster-data 2011 (clusterdata-2011-2) ``task_events`` (headerless CSV, event log).

    One record per task (job ID, task index) whose event sequence contains SUBMIT -> SCHEDULE ->
    FINISH: arrival = time of the last SUBMIT (time > 0) before that SCHEDULE; duration = FINISH time -
    SCHEDULE time. Times are microseconds in the trace (format document), converted to seconds.
    Events at time 0 happened before the trace window, so such a SUBMIT gives *no* arrival.
    Tasks without a FINISH in the file are counted as ``incomplete_tasks`` and dropped.

    CPU and memory requests in this trace are *normalized* to the largest machine (0..1). Converting
    them to cores/bytes needs a reference machine size, which the dataset does not publish: options
    ``reference_cpu_cores`` and ``reference_memory_gib`` must be set explicitly (catalog entry or
    override) or the fields are missing. The trace has no GPU column, so ``gpus`` is missing (the
    catalog entry declares an explicit default of 0). replicas = 1; priority = trace priority (0-11).
    """

    FORMAT = "google-2011-task-events"
    DESCRIPTION = "Google cluster-data 2011 task_events (event log, aggregated per task)"
    REQUIRED_COLUMNS = ("time", "job_id", "task_index", "event_type", "scheduling_class", "priority",
                        "cpu_request", "memory_request")
    PROVIDES = ("arrival_s", "duration_s", "cpu_cores", "memory_bytes", "replicas", "priority", "workload_class")
    OPTIONS = {"reference_cpu_cores": "cores of a machine with normalized CPU capacity 1.0 (assumption)",
               "reference_memory_gib": "GiB of a machine with normalized memory capacity 1.0 (assumption)"}
    SUBMIT, SCHEDULE, FINISH = 0, 1, 4
    US = 1e-6

    def records(self, rows, stats):
        ref_cpu = self.options.get("reference_cpu_cores")
        ref_mem = self.options.get("reference_memory_gib")
        tasks: dict[tuple[str, str], dict[str, Any]] = {}
        done: list[TraceRecord] = []
        for line, row in rows:
            key = (str(row["job_id"]), str(row["task_index"]))
            t = _row_num(line, row, "time")
            ev = _row_num(line, row, "event_type")
            st = tasks.setdefault(key, {"submit": None, "schedule": None, "emitted": False})
            if st["emitted"] or t is None or ev is None:
                continue
            if ev == self.SUBMIT:
                st["submit"] = (t, line, row) if t > 0 else None
                st["schedule"] = None
            elif ev == self.SCHEDULE and st["schedule"] is None:
                st["schedule"] = (t, line, row)
            elif ev == self.FINISH and st["schedule"] is not None:
                st["emitted"] = True
                sub, sch = st["submit"], st["schedule"]
                src = sub[2] if sub else sch[2]
                cpu, mem = _row_num(line, src, "cpu_request"), _row_num(line, src, "memory_request")
                prio = _row_num(line, src, "priority")
                done.append(TraceRecord(
                    row=sub[1] if sub else sch[1], raw_id=f"{key[0]}/{key[1]}",
                    arrival_s=sub[0] * self.US if sub else None,
                    duration_s=(t - sch[0]) * self.US,
                    cpu_cores=cpu * float(ref_cpu) if cpu is not None and ref_cpu is not None else None,
                    memory_bytes=mem * float(ref_mem) * GIB if mem is not None and ref_mem is not None else None,
                    gpus=None, replicas=1, priority=int(prio) if prio is not None else None,
                    workload_class=f"sched-class-{src.get('scheduling_class') or 'unknown'}",
                    raw={"submit_line": sub[1] if sub else None, "schedule_line": sch[1], "finish_line": line,
                         "submit_time_us": sub[0] if sub else None, "schedule_time_us": sch[0],
                         "finish_time_us": t, "cpu_request": src.get("cpu_request"),
                         "memory_request": src.get("memory_request"), "priority": src.get("priority"),
                         "scheduling_class": src.get("scheduling_class")},
                ))
        stats["tasks_seen"] += len(tasks)
        stats["incomplete_tasks"] += sum(1 for s in tasks.values() if not s["emitted"])
        yield from done


# --------------------------------------------------------------------------- Azure LLM inference 2023


@register_adapter
class AzureLLMInference(TraceAdapter):
    """Azure LLM inference trace 2023 (``AzureLLMInferenceTrace_*.csv``): request arrivals only.

    arrival = TIMESTAMP (UTC assumed; only offsets matter). The dataset has **no** CPU, memory, GPU
    or duration columns: those fields are missing for every row and must be given as explicit
    ``defaults`` (recorded in provenance) or the load is rejected. Token counts are kept in ``raw``.
    """

    FORMAT = "azure-llm-inference"
    DESCRIPTION = "Azure LLM inference trace 2023 (request arrivals with token counts; no resources/durations)"
    REQUIRED_COLUMNS = ("TIMESTAMP", "ContextTokens", "GeneratedTokens")
    PROVIDES = ("arrival_s", "replicas", "workload_class")

    @staticmethod
    def _ts(value: str) -> float:
        s = value.strip()
        base, _, frac = s.partition(".")
        dt = datetime.strptime(base, "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc)  # noqa: UP017
        return dt.timestamp() + (float(f"0.{frac}") if frac else 0.0)

    def records(self, rows, stats):
        for line, row in rows:
            raw_ts = _cell(row, "TIMESTAMP")
            try:
                arrival = self._ts(str(raw_ts)) if raw_ts is not None else None
            except ValueError:
                raise ValueError(f"line {line}, column 'TIMESTAMP': {raw_ts!r} is not 'YYYY-MM-DD HH:MM:SS[.f]'") \
                    from None
            yield TraceRecord(row=line, raw_id=f"req-{line}", arrival_s=arrival, replicas=1,
                              workload_class="llm-request", raw=dict(row))
