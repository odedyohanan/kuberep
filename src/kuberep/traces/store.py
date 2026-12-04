"""Raw trace storage: bundled files, on-demand download, local cache, sha256 verification, row reading.

Cache layout (never inside the repository)::

    $KUBEREP_HOME/traces/<trace-name>/<sha256[:16]>/<filename>
    $KUBEREP_HOME/traces/<trace-name>/<sha256[:16]>/retrieval.json   # url, sha256, size, retrieved_at

Remote traces are downloaded **only** by ``fetch()`` (CLI: ``kuberep traces fetch NAME``); loading a
remote trace that is not cached fails with a hint instead of downloading implicitly.

TLS: the default context honours ``SSL_CERT_FILE`` / ``SSL_CERT_DIR``; ``KUBEREP_EXTRA_CA_FILE`` (a PEM
bundle, e.g. for a TLS-intercepting proxy) is added on top when set.
"""

from __future__ import annotations

import csv
import gzip
import hashlib
import io
import json
import os
import ssl
import tarfile
import time
import urllib.request
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import IO, Any

from ..config import Trace
from ..errors import ConfigError, KubeREPError, PrerequisiteError
from ..state import home

MAX_DOWNLOAD_BYTES = 2 * 1024**3  # hard ceiling for any single trace file (2 GiB)
CHUNK = 1 << 20


class TraceIntegrityError(KubeREPError):
    """A trace file's sha256 does not match the catalog entry."""


def traces_home() -> Path:
    return home() / "traces"


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(CHUNK), b""):
            h.update(chunk)
    return h.hexdigest()


def _filename(trace: Trace) -> str:
    src = trace.spec.source
    return Path(src.file or src.url.split("?", 1)[0]).name  # type: ignore[union-attr]


def cache_dir(trace: Trace) -> Path:
    return traces_home() / trace.metadata.name / trace.spec.source.sha256[:16]


def cached_path(trace: Trace) -> Path:
    return cache_dir(trace) / _filename(trace)


def is_bundled(trace: Trace) -> bool:
    return trace.spec.source.file is not None


def local_path(trace: Trace, trace_dir: Path | None) -> Path:
    """Path of the raw file (bundled or cached); does not check existence."""
    if is_bundled(trace):
        if trace_dir is None:
            raise ConfigError(f"trace '{trace.metadata.name}': unknown catalog directory for bundled file")
        return (trace_dir / str(trace.spec.source.file)).resolve()
    return cached_path(trace)


def is_available(trace: Trace, trace_dir: Path | None) -> bool:
    return local_path(trace, trace_dir).is_file()


def retrieval_info(trace: Trace, trace_dir: Path | None) -> dict[str, Any]:
    """Where the raw bytes came from. Bundled: the file in the package; remote: retrieval.json."""
    if is_bundled(trace):
        return {"origin": "bundled", "file": f"catalog/traces/{trace.spec.source.file}",
                "retrieved_at": None, "excerpt": trace.spec.excerpt or None}
    meta = cache_dir(trace) / "retrieval.json"
    if meta.is_file():
        return {"origin": "downloaded", **json.loads(meta.read_text())}
    return {"origin": "remote", "cached": False}


def verify(trace: Trace, path: Path) -> str:
    digest = sha256_file(path)
    if digest != trace.spec.source.sha256:
        raise TraceIntegrityError(
            f"trace '{trace.metadata.name}': sha256 mismatch for {path.name} "
            f"(expected {trace.spec.source.sha256}, got {digest})",
            hint="the file is corrupt or the upstream changed; re-fetch with --force or update the catalog pin",
        )
    return digest


def ssl_context() -> ssl.SSLContext:
    ctx = ssl.create_default_context()  # honours SSL_CERT_FILE / SSL_CERT_DIR
    extra = os.environ.get("KUBEREP_EXTRA_CA_FILE")
    if extra and Path(extra).expanduser().is_file():
        ctx.load_verify_locations(cafile=str(Path(extra).expanduser()))
    return ctx


def fetch(trace: Trace, trace_dir: Path | None = None, *, force: bool = False,
          timeout: float = 120.0) -> Path:
    """Download a remote trace into the cache (verified), or verify a bundled/cached one."""
    if is_bundled(trace):
        p = local_path(trace, trace_dir)
        if not p.is_file():
            raise ConfigError(f"bundled trace file missing: {p.name}")
        verify(trace, p)
        return p
    src = trace.spec.source
    dest = cached_path(trace)
    if dest.is_file() and not force:
        verify(trace, dest)
        return dest
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_suffix(dest.suffix + ".part")
    limit = min(MAX_DOWNLOAD_BYTES, int(src.size_bytes * 1.05) + CHUNK if src.size_bytes else MAX_DOWNLOAD_BYTES)
    req = urllib.request.Request(str(src.url), headers={"User-Agent": "kuberep-trace-fetch"})
    h = hashlib.sha256()
    size = 0
    try:
        with urllib.request.urlopen(req, timeout=timeout, context=ssl_context()) as resp, part.open("wb") as out:
            length = resp.headers.get("Content-Length")
            if length and int(length) > limit:
                raise ConfigError(f"trace '{trace.metadata.name}': remote file is {int(length)} bytes, "
                                  f"above the expected bound {limit}")
            while True:
                chunk = resp.read(CHUNK)
                if not chunk:
                    break
                size += len(chunk)
                if size > limit:
                    raise ConfigError(f"trace '{trace.metadata.name}': download exceeded {limit} bytes; aborted")
                h.update(chunk)
                out.write(chunk)
    except OSError as exc:
        part.unlink(missing_ok=True)
        if isinstance(exc, ssl.SSLError) or isinstance(getattr(exc, "reason", None), ssl.SSLError):
            raise PrerequisiteError(f"TLS error fetching {src.url}: {exc}",
                                    hint="behind a TLS-intercepting proxy set SSL_CERT_FILE or KUBEREP_EXTRA_CA_FILE "
                                         "to a PEM bundle that includes the proxy CA") from exc
        raise KubeREPError(f"download of {src.url} failed: {exc}") from exc
    except BaseException:
        part.unlink(missing_ok=True)
        raise
    digest = h.hexdigest()
    if digest != src.sha256:
        part.unlink(missing_ok=True)
        raise TraceIntegrityError(f"trace '{trace.metadata.name}': downloaded sha256 {digest} does not match the "
                                  f"pinned {src.sha256}; nothing was cached")
    part.replace(dest)
    (dest.parent / "retrieval.json").write_text(json.dumps({
        "url": src.url, "sha256": digest, "size_bytes": size,
        "retrieved_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    }, indent=2) + "\n")
    return dest


def require_local(trace: Trace, trace_dir: Path | None) -> Path:
    """Return the verified local raw file, never downloading."""
    p = local_path(trace, trace_dir)
    if not p.is_file():
        if is_bundled(trace):
            raise ConfigError(f"bundled trace file missing: {p.name}")
        raise ConfigError(
            f"trace '{trace.metadata.name}' is a remote dataset ({trace.spec.source.size_bytes or '?'} bytes) "
            "and is not in the local cache; KubeREP never downloads datasets implicitly",
            hint=f"kuberep traces fetch {trace.metadata.name}",
        )
    verify(trace, p)
    return p


@contextmanager
def open_text(trace: Trace, path: Path) -> Iterator[IO[str]]:
    src = trace.spec.source
    if src.compression == "gzip":
        with gzip.open(path, "rt", newline="", encoding="utf-8") as f:
            yield f
    elif src.compression == "tar.gz":
        with tarfile.open(path, "r:gz") as tf:
            try:
                member = tf.getmember(str(src.member))
            except KeyError as exc:
                raise ConfigError(f"trace '{trace.metadata.name}': archive has no member '{src.member}'") from exc
            raw = tf.extractfile(member)
            if raw is None:
                raise ConfigError(f"trace '{trace.metadata.name}': archive member '{src.member}' is not a file")
            with io.TextIOWrapper(raw, encoding="utf-8", newline="") as f:
                yield f
    else:
        with path.open("r", encoding="utf-8", newline="") as f:
            yield f


def iter_rows(trace: Trace, path: Path) -> Iterator[tuple[int, dict[str, Any]]]:
    """Yield ``(line_number, row_dict)``; CSV (header or declared columns) or JSON-lines."""
    src = trace.spec.source
    with open_text(trace, path) as f:
        if _filename(trace).endswith((".jsonl", ".jsonl.gz")) or (src.member or "").endswith(".jsonl"):
            for i, line in enumerate(f, start=1):
                if line.strip():
                    try:
                        obj = json.loads(line)
                    except json.JSONDecodeError as exc:
                        raise ConfigError(f"trace '{trace.metadata.name}' line {i}: invalid JSON: {exc}") from exc
                    if not isinstance(obj, dict):
                        raise ConfigError(f"trace '{trace.metadata.name}' line {i}: expected a JSON object")
                    yield i, obj
            return
        reader = csv.reader(f)
        if src.header:
            try:
                columns = [c.strip() for c in next(reader)]
            except StopIteration:
                return
            first = 2
        else:
            columns, first = list(src.columns), 1
        for i, cells in enumerate(reader, start=first):
            if not cells:
                continue
            if len(cells) != len(columns):
                raise ConfigError(f"trace '{trace.metadata.name}' line {i}: {len(cells)} cells, "
                                  f"schema has {len(columns)} columns")
            yield i, dict(zip(columns, cells, strict=True))
