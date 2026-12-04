"""Normalization: ``TraceRecord`` list (raw, canonical units) -> canonical ``BatchWorkload``.

Steps, in this order (all counted in ``provenance.counts``; see docs/traces.md):

1. **Missing / invalid fields.** A required field that is ``None`` (or invalid: negative duration,
   replicas < 1, negative resources) is filled *only* from an explicit ``defaults`` entry (trace
   catalog entry or user parameter). Otherwise ``on_missing=error`` (default) rejects the load
   with the offending line numbers, and ``on_missing=skip`` drops the row (counted per field).
   ``arrival_s`` can never be defaulted.
2. **Order.** Stable sort by (arrival, raw line, raw id).
3. **Window.** Keep records with ``origin + window_start_s <= arrival < origin + window_start_s + window_s``
   where ``origin`` is the earliest arrival (trace seconds).
4. **Sample** down to ``max_jobs``: ``first`` (earliest N), ``stride`` (every k-th, deterministic) or
   ``random`` (``random.Random(seed).sample``, order preserved). The seed only matters for ``random``
   and only when there are more eligible records than ``max_jobs`` (``provenance.seed_effective``).
5. **Time.** ``arrival_s = (arrival - first_selected_arrival) / compression``; idle gaps longer
   than ``max_gap_s`` (after compression) are shortened to ``max_gap_s``. Durations are divided by
   ``compression`` too when ``compress_durations`` (keeps offered load shape), then clipped to
   ``[min_duration_s, max_duration_s]``.
6. **Resources.** cores x ``cpu_scale`` -> integer millicores (a non-zero request never rounds to 0:
   floor of 1m); bytes x ``memory_scale`` -> MiB rounded up; fractional GPUs -> ``gpu_rounding``
   (ceil | floor | reject) because Kubernetes extended resources are integers; replicas clipped to
   ``max_replicas``. Priorities are used only with ``use_priority``.
"""

from __future__ import annotations

import math
import random
import re
from collections import Counter
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from ..config import Trace, format_validation_error
from ..errors import ConfigError
from ..workloads.model import BatchWorkload, Job
from .records import REQUIRED_FIELDS, TraceRecord

DEFAULT_KEYS = {"duration_s": "duration_s", "cpu": "cpu_cores", "memory": "memory_bytes", "gpus": "gpus",
                "replicas": "replicas", "priority": "priority", "queue": "queue"}


class NormalizeParams(BaseModel):
    model_config = ConfigDict(extra="forbid")

    max_jobs: int = Field(200, ge=1, le=5000)
    sample: Literal["first", "random", "stride"] = "random"
    window_start_s: float = Field(0.0, ge=0)
    window_s: float | None = Field(None, gt=0)
    compression: float = Field(1.0, gt=0)
    compress_durations: bool = True
    max_gap_s: float | None = Field(None, ge=0)
    min_duration_s: float | None = Field(None, ge=0)
    max_duration_s: float | None = Field(None, gt=0)
    cpu_scale: float = Field(1.0, gt=0)
    memory_scale: float = Field(1.0, gt=0)
    gpu_rounding: Literal["ceil", "floor", "reject"] = "ceil"
    max_replicas: int | None = Field(None, ge=1)
    on_missing: Literal["error", "skip"] = "error"
    defaults: dict[str, Any] = Field(default_factory=dict)
    use_priority: bool = False


NORMALIZE_KEYS = set(NormalizeParams.model_fields)


def effective_params(trace: Trace, params: dict[str, Any] | None) -> tuple[NormalizeParams, dict[str, Any], list[str]]:
    """Merge built-in defaults < trace catalog ``normalization`` < user/scenario parameters.

    Returns (params, adapter options, notes). ``None`` values in user params mean "not set".
    """
    params = dict(params or {})
    notes: list[str] = []
    merged: dict[str, Any] = {k: v for k, v in trace.spec.normalization.items()}
    if params.get("max_jobs") is None and params.get("jobs") is not None:
        params["max_jobs"] = params["jobs"]
        notes.append(f"max_jobs taken from scenario parameter jobs={params['jobs']}")
    for k, v in params.items():
        if k in NORMALIZE_KEYS and v is not None:
            if k == "defaults":
                merged["defaults"] = {**dict(merged.get("defaults") or {}), **dict(v)}
            else:
                merged[k] = v
    try:
        np = NormalizeParams.model_validate(merged)
    except ValidationError as exc:
        raise ConfigError(format_validation_error(exc, f"trace '{trace.metadata.name}' normalization")) from exc
    unknown = set(np.defaults) - set(DEFAULT_KEYS)
    if unknown:
        raise ConfigError(f"unknown default field(s) {sorted(unknown)}",
                          hint=f"defaults may set: {', '.join(DEFAULT_KEYS)} (arrival can never be defaulted)")
    options = {**trace.spec.options, **dict(params.get("trace_options") or {})}
    return np, options, notes


def _default_value(key: str, value: Any) -> Any:
    from kubernetes.utils.quantity import parse_quantity

    try:
        if key in ("cpu", "memory"):
            return float(parse_quantity(str(value)))
        if key in ("duration_s", "gpus"):
            return float(value)
        if key in ("replicas", "priority"):
            return int(value)
        return str(value)
    except (TypeError, ValueError) as exc:
        raise ConfigError(f"default for '{key}' is invalid: {value!r}") from exc


def _invalid(rec: TraceRecord) -> list[str]:
    bad = []
    if rec.duration_s is not None and rec.duration_s < 0:
        bad.append("duration_s")
    if rec.replicas is not None and rec.replicas < 1:
        bad.append("replicas")
    for f in ("cpu_cores", "memory_bytes", "gpus"):
        v = getattr(rec, f)
        if v is not None and v < 0:
            bad.append(f)
    return bad


def _dns(value: str | None, fallback: str) -> str:
    s = re.sub(r"[^a-z0-9-]+", "-", (value or "").lower()).strip("-")[:40].strip("-")
    return s or fallback


def normalize(records: list[TraceRecord], trace: Trace, np: NormalizeParams, seed: int,
              stats: Counter | None = None) -> tuple[BatchWorkload, dict[str, Any]]:
    """Returns the workload (provenance filled except raw-source info) and the counts dict."""
    counts: Counter = Counter(stats or {})
    counts["records_parsed"] = len(records)
    defaults = {DEFAULT_KEYS[k]: _default_value(k, v) for k, v in np.defaults.items()}

    # 1. missing / invalid fields
    kept: list[tuple[TraceRecord, list[str]]] = []
    errors: dict[str, list[int]] = {}
    for rec in records:
        invalid = _invalid(rec)
        for f in invalid:
            counts[f"invalid:{f}"] += 1
            setattr(rec, f, None)
        defaulted, unresolved = [], []
        for f in rec.missing():
            if f in defaults and f != "arrival_s":
                setattr(rec, f, defaults[f])
                defaulted.append(f)
            else:
                unresolved.append(f)
        if unresolved:
            if np.on_missing == "skip":
                for f in unresolved:
                    counts[f"skipped_missing:{f}"] += 1
                counts["skipped_rows"] += 1
                continue
            for f in unresolved:
                errors.setdefault(f, []).append(rec.row)
            continue
        for f in defaulted:
            counts[f"defaults_applied:{f}"] += 1
        kept.append((rec, defaulted))
    if errors:
        user = {v: k for k, v in DEFAULT_KEYS.items()}
        detail = "; ".join(f"{user.get(f, f)}: {len(rows)} row(s), first at line(s) {rows[:5]}"
                           for f, rows in sorted(errors.items()))
        raise ConfigError(
            f"trace '{trace.metadata.name}' has rows with missing or invalid required fields ({detail})",
            hint="KubeREP never invents trace values: pass explicit defaults (e.g. -p 'defaults={duration_s: 60}'), "
                 "which are recorded in provenance, or on_missing=skip to drop such rows",
        )

    # 2. order
    kept.sort(key=lambda x: (x[0].arrival_s, x[0].row, x[0].raw_id))
    # 3. window
    origin = kept[0][0].arrival_s if kept else 0.0
    lo = origin + np.window_start_s
    hi = lo + np.window_s if np.window_s is not None else math.inf
    windowed = [x for x in kept if lo <= x[0].arrival_s < hi]  # type: ignore[operator]
    counts["in_window"] = len(windowed)
    # 4. sample
    n = len(windowed)
    seed_effective = False
    if n > np.max_jobs:
        if np.sample == "first":
            chosen = windowed[: np.max_jobs]
        elif np.sample == "stride":
            step = n / np.max_jobs
            chosen = [windowed[int(i * step)] for i in range(np.max_jobs)]
        else:
            idx = sorted(random.Random(seed).sample(range(n), np.max_jobs))
            chosen = [windowed[i] for i in idx]
            seed_effective = True
    else:
        chosen = windowed
    counts["selected"] = len(chosen)
    if not chosen:
        raise ConfigError(f"trace '{trace.metadata.name}': no records left after filtering/windowing",
                          hint="check window_start_s/window_s, on_missing and adapter filters")

    # 5 + 6. time and resources
    t0 = chosen[0][0].arrival_s
    jobs: list[Job] = []
    prev_raw, prev_out = 0.0, 0.0
    for i, (rec, defaulted) in enumerate(chosen):
        offset = (rec.arrival_s - t0) / np.compression  # type: ignore[operator]
        gap = offset - prev_raw
        prev_raw = offset
        if np.max_gap_s is not None and gap > np.max_gap_s:
            counts["gaps_collapsed"] += 1
            gap = np.max_gap_s
        arrival = prev_out + gap
        prev_out = arrival
        dur = float(rec.duration_s)  # type: ignore[arg-type]
        if np.compress_durations:
            dur /= np.compression
        if np.min_duration_s is not None and dur < np.min_duration_s:
            dur, counts["durations_raised_to_min"] = np.min_duration_s, counts["durations_raised_to_min"] + 1
        if np.max_duration_s is not None and dur > np.max_duration_s:
            dur, counts["durations_clipped_to_max"] = np.max_duration_s, counts["durations_clipped_to_max"] + 1
        cores = float(rec.cpu_cores) * np.cpu_scale  # type: ignore[arg-type]
        millis = round(cores * 1000)
        if cores > 0 and millis < 1:
            millis, counts["cpu_raised_to_1m"] = 1, counts["cpu_raised_to_1m"] + 1
        mem_mib = math.ceil(float(rec.memory_bytes) * np.memory_scale / 2**20)  # type: ignore[arg-type]
        g = float(rec.gpus)  # type: ignore[arg-type]
        if not g.is_integer():
            if np.gpu_rounding == "reject":
                raise ConfigError(f"trace '{trace.metadata.name}' line {rec.row}: fractional GPU request {g}",
                                  hint="Kubernetes extended resources are integers; use gpu_rounding=ceil|floor")
            counts[f"gpus_rounded_{np.gpu_rounding}"] += 1
            g = math.ceil(g) if np.gpu_rounding == "ceil" else math.floor(g)
        replicas = int(rec.replicas)  # type: ignore[arg-type]
        if np.max_replicas is not None and replicas > np.max_replicas:
            replicas, counts["replicas_clipped"] = np.max_replicas, counts["replicas_clipped"] + 1
        source: dict[str, Any] = {"trace": trace.metadata.name, "line": rec.row, "raw_id": rec.raw_id,
                                  "raw": rec.raw}
        if defaulted:
            source["defaulted"] = sorted(defaulted)
        if rec.gpu_model:
            source["gpu_model"] = rec.gpu_model
        jobs.append(Job(
            id=f"job-{i:04d}", arrival_s=round(arrival, 3), workload_class=_dns(rec.workload_class, "trace"),
            replicas=replicas, cpu=f"{millis}m", memory=f"{mem_mib}Mi", gpus=int(g),
            duration_s=round(dur, 3), priority=rec.priority if np.use_priority else None,
            queue=rec.queue, source=source,
        ))
    eff = np.model_dump(mode="json")
    wl = BatchWorkload(
        name=f"trace-{trace.metadata.name}", kind="trace-derived", seed=seed,
        generator=f"kuberep.traces/{trace.spec.format}/v1", parameters=eff, jobs=jobs,
        provenance={"seed_effective": seed_effective, "time_origin_trace_s": t0, "window_origin_trace_s": origin},
    )
    return wl, {k: counts[k] for k in sorted(counts)}


__all__ = ["NormalizeParams", "REQUIRED_FIELDS", "effective_params", "normalize"]
