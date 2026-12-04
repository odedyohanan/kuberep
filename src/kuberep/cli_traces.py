"""``kuberep traces``: trace catalog, explicit dataset download, offline normalization."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Annotated

import typer

traces_app = typer.Typer(help="Trace catalog: list, inspect, fetch and normalize workload traces", no_args_is_help=True)

JsonOpt = Annotated[bool, typer.Option("--json", help="machine-readable JSON output")]


def _out(data, as_json: bool) -> None:
    from .cli import _out as out

    out(data, as_json)


def _params(items):
    from .cli import _params as p

    return p(items)


@traces_app.command("list")
def traces_list(as_json: JsonOpt = False) -> None:
    """List catalog traces with license, origin (bundled/remote) and local availability."""
    from .catalog import Catalog
    from .traces import store

    cat = Catalog.load()
    rows = []
    for name, t in sorted(cat.traces.items()):
        d = cat.trace_dirs.get(name)
        rows.append({"name": name, "format": t.spec.format, "license": t.spec.license,
                     "origin": "bundled" if store.is_bundled(t) else "remote",
                     "available": store.is_available(t, d), "size_bytes": t.spec.source.size_bytes,
                     "description": t.metadata.description})
    if as_json:
        _out(rows, True)
        return
    typer.echo(f"{'NAME':<30} {'LICENSE':<12} {'ORIGIN':<8} {'LOCAL':<6} {'SIZE':>10}  DESCRIPTION")
    for r in rows:
        lic = r["license"] if len(r["license"]) <= 12 else r["license"][:11] + "~"
        typer.echo(f"{r['name']:<30} {lic:<12} {r['origin']:<8} {'yes' if r['available'] else 'no':<6} "
                   f"{r['size_bytes'] or '?':>10}  {r['description']}")


@traces_app.command("inspect")
def traces_inspect(name: str, as_json: JsonOpt = False) -> None:
    """Show schema, license, attribution, provenance, size and cache state of a trace."""
    from .traces import inspect

    _out(inspect(name), as_json)


@traces_app.command("fetch")
def traces_fetch(name: str, force: Annotated[bool, typer.Option("--force", help="re-download even if cached")] = False,
                 yes: Annotated[bool, typer.Option("--yes", "-y", help="do not ask for confirmation")] = False,
                 as_json: JsonOpt = False) -> None:
    """Download a remote trace into $KUBEREP_HOME/traces and verify its pinned sha256 (bundled: verify only)."""
    import sys

    from .traces import get_trace, store

    trace, tdir = get_trace(name)
    if not store.is_bundled(trace) and not store.is_available(trace, tdir) and not yes and sys.stdin.isatty():
        typer.confirm(f"download {trace.spec.source.url} ({trace.spec.source.size_bytes or '?'} bytes, "
                      f"license {trace.spec.license})?", abort=True)
    path = store.fetch(trace, tdir, force=force)
    info = {"name": name, "path": str(path), "sha256": trace.spec.source.sha256, "verified": True,
            "size_bytes": path.stat().st_size, "license": trace.spec.license,
            "attribution": trace.spec.attribution, "retrieval": store.retrieval_info(trace, tdir)}
    _out(info, as_json)


@traces_app.command("normalize")
def traces_normalize(
    name: str,
    seed: Annotated[int, typer.Option("--seed")] = 0,
    param: Annotated[list[str] | None, typer.Option("--param", "-p", help="normalization parameter KEY=VALUE")] = None,
    out: Annotated[Path | None, typer.Option("--out", "-o", help="write the workload (JSON) to this file")] = None,
    jsonl: Annotated[bool, typer.Option("--jsonl", help="print jobs as JSON lines instead of a summary")] = False,
    as_json: JsonOpt = False,
) -> None:
    """Normalize a trace into the canonical BatchWorkload without a cluster.

    The written file can be replayed with `workload.source: file` (set `workload.file: PATH` in an experiment YAML)."""
    from .traces import load_workload

    wl = load_workload(name, _params(param), seed)
    if out is not None:
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(wl.model_dump(mode="json"), indent=1, sort_keys=True) + "\n")
    if jsonl:
        typer.echo(wl.to_jsonl(), nl=False)
        return
    prov = wl.provenance
    summary = {"trace": name, "seed": wl.seed, "workload_checksum": wl.checksum(), "totals": wl.totals(),
               "seed_effective": prov.get("seed_effective"), "generator": wl.generator,
               "license": prov.get("license"), "attribution": prov.get("attribution"),
               "raw_sha256": prov.get("raw", {}).get("sha256"),
               "normalization": prov.get("normalization"), "assumptions": prov.get("assumptions")}
    if out is not None:
        summary["written"] = str(out)
    _out(summary, as_json)


def register(app: typer.Typer) -> None:
    app.add_typer(traces_app, name="traces")
