"""Trace catalog, ingestion and normalization.

    raw file (bundled or fetched+cached, sha256-verified)
      -> adapter (one per dataset format)       -> TraceRecord[]   raw columns kept, canonical units
      -> normalize (documented, parameterized)   -> BatchWorkload   kind=trace-derived, provenance

``load_workload`` is the entry point used by the batch scenario runner for ``workload_source=trace``.
"""

from __future__ import annotations

from collections import Counter
from pathlib import Path
from typing import Any

from ..config import Trace
from ..workloads.model import BatchWorkload
from . import store
from .adapters import ADAPTERS, TraceAdapter, get_adapter, register_adapter
from .normalize import NormalizeParams, effective_params, normalize
from .records import TraceRecord


def _catalog(catalog: Any = None) -> Any:
    if catalog is not None:
        return catalog
    from ..catalog import Catalog

    return Catalog.load()


def get_trace(name: str, catalog: Any = None) -> tuple[Trace, Path | None]:
    cat = _catalog(catalog)
    return cat.trace(name), cat.trace_dirs.get(name)


def read_records(name: str, *, options: dict[str, Any] | None = None, catalog: Any = None,
                 stats: Counter | None = None) -> list[TraceRecord]:
    """Parse the verified local raw file into records (no normalization). Never downloads."""
    trace, tdir = get_trace(name, catalog)
    path = store.require_local(trace, tdir)
    adapter = get_adapter(trace.spec.format, {**trace.spec.options, **(options or {})})
    return list(adapter.parse(store.iter_rows(trace, path), stats if stats is not None else Counter()))


def provenance(trace: Trace, tdir: Path | None) -> dict[str, Any]:
    s = trace.spec
    src = s.source
    return {
        "type": "trace",
        "trace": trace.metadata.name,
        "dataset": s.dataset,
        "version": s.version,
        "format": s.format,
        "homepage": s.homepage,
        "license": s.license,
        "license_url": s.license_url,
        "redistributable": s.redistributable,
        "attribution": s.attribution,
        "citation": s.citation,
        "raw": {
            "url": src.url, "file": src.file, "sha256": src.sha256, "sha256_verified": True,
            "size_bytes": src.size_bytes, "compression": src.compression, "member": src.member,
            **{f"retrieval_{k}": v for k, v in store.retrieval_info(trace, tdir).items()},
        },
        "assumptions": list(s.assumptions),
    }


def load_workload(name: str, params: dict[str, Any] | None = None, seed: int = 0, *,
                  catalog: Any = None) -> BatchWorkload:
    """Load catalog trace ``name`` and normalize it into a canonical, seeded ``BatchWorkload``.

    ``params`` may contain any ``NormalizeParams`` field (others, e.g. runner parameters, are
    ignored) plus ``trace_options`` (adapter option overrides). Remote traces must be fetched first.
    """
    trace, tdir = get_trace(name, catalog)
    np, options, notes = effective_params(trace, params)
    stats: Counter = Counter()
    records = read_records(name, options=options, catalog=catalog, stats=stats)
    wl, counts = normalize(records, trace, np, int(seed or 0), stats)
    prov = provenance(trace, tdir)
    prov.update(wl.provenance)
    prov["normalization"] = {"parameters": wl.parameters, "adapter_options": options, "counts": counts,
                             "notes": notes, "procedure": "docs/traces.md#normalization"}
    defaulted = {k.split(":", 1)[1]: v for k, v in counts.items() if k.startswith("defaults_applied:")}
    for field, n in sorted(defaulted.items()):
        used = sum(1 for j in wl.jobs if field in j.source.get("defaulted", ()))
        prov["assumptions"].append(f"{_user_key(field)}: missing in {n} parsed record(s) ({used} of the {len(wl.jobs)} "
                                   f"replayed jobs); filled with explicit default "
                                   f"{np.defaults.get(_user_key(field))!r}")
    wl.provenance = prov
    return wl


def _user_key(field: str) -> str:
    from .normalize import DEFAULT_KEYS

    return next((k for k, v in DEFAULT_KEYS.items() if v == field), field)


def inspect(name: str, catalog: Any = None) -> dict[str, Any]:
    trace, tdir = get_trace(name, catalog)
    s = trace.spec
    path = store.local_path(trace, tdir)
    adapter_cls = ADAPTERS.get(s.format)
    return {
        "name": name,
        "status": trace.status.value,
        "description": trace.metadata.description,
        "dataset": s.dataset, "version": s.version, "format": s.format,
        "adapter": adapter_cls.DESCRIPTION if adapter_cls else "(unknown format)",
        "license": s.license, "license_url": s.license_url, "redistributable": s.redistributable,
        "attribution": s.attribution, "citation": s.citation, "homepage": s.homepage,
        "origin": "bundled" if store.is_bundled(trace) else "remote",
        "source": s.source.model_dump(exclude_none=True, exclude_defaults=True) | {"sha256": s.source.sha256},
        "size_bytes": path.stat().st_size if path.is_file() else s.source.size_bytes,
        "available_locally": path.is_file(),
        "cache_path": None if store.is_bundled(trace) else str(store.cached_path(trace)),
        "retrieval": store.retrieval_info(trace, tdir),
        "excerpt": s.excerpt or None,
        "schema": [c.model_dump(exclude_defaults=True) for c in s.schema_],
        "provides": list(adapter_cls.PROVIDES) if adapter_cls else [],
        "adapter_options": s.options,
        "normalization_defaults": s.normalization,
        "assumptions": s.assumptions,
    }


def validate_traces(catalog: Any) -> list[str]:
    """Catalog cross-checks: known adapter, valid options, bundled file present with matching sha256."""
    problems = []
    for name, trace in catalog.traces.items():
        try:
            get_adapter(trace.spec.format, trace.spec.options)
            effective_params(trace, {})
            if store.is_bundled(trace):
                store.require_local(trace, catalog.trace_dirs.get(name))
        except Exception as exc:  # noqa: BLE001
            problems.append(f"trace {name}: {exc}")
    return problems


__all__ = ["ADAPTERS", "NormalizeParams", "TraceAdapter", "TraceRecord", "get_adapter", "get_trace", "inspect",
           "load_workload", "read_records", "register_adapter", "store", "validate_traces"]
