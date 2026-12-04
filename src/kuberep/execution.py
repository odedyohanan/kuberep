"""Experiment execution: everything that happens inside ``Lab.run``.

Responsibilities: pre-run guards (env lock, leftover runs, capabilities, parameters, seed), the
resolved effective configuration, reproducibility records, collectors, runner invocation with
failure/interrupt/SIGTERM handling, cleanup verification and artifact finalization.
"""

from __future__ import annotations

import contextlib
import fcntl
import hashlib
import json
import logging
import secrets
import signal
import subprocess
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from typing import TYPE_CHECKING, Any

from . import tools
from .errors import CapabilityError, ConfigError, ExperimentError, ExperimentTimeout, KubeREPError
from .observe.clock import anchor, reanchor
from .observe.collectors import COLLECTORS, validate_collectors
from .results import ArtifactWriter, ExperimentResult, host_info, new_run_id
from .safety import RUN_LABEL, WORKLOAD_NAMESPACE
from .scenarios import RUNNERS, RunContext
from .scheduling import get_stack

if TYPE_CHECKING:  # pragma: no cover
    from .lab import Lab

log = logging.getLogger("kuberep.execution")

DEFAULT_COLLECTORS = ["kubernetes-events", "node-inventory"]

NONDETERMINISM = [
    "Kubernetes controllers/schedulers run concurrently; placement ties and event ordering may differ between runs.",
    "Client-side timings include watch delivery delay (typically ms) and host load.",
    "Submission lag (actual - planned arrival) is measured and reported as submission_lag_s.",
    "KWOK stage processing adds controller latency; create/ready delays are pinned to 0 and completion "
    "delay equals the declared duration (jitter disabled).",
]


@contextlib.contextmanager
def env_lock(lab: Lab, what: str = "an experiment") -> Iterator[None]:
    """Exclusive per-environment lock for anything that changes experiment state (run, reset, stack
    switch, component changes, down). Re-entrant within a process (run -> reset)."""
    path = lab.state.dir / "run.lock"
    key = str(path)
    if _HELD.get(key):
        _HELD[key] += 1
        try:
            yield
        finally:
            _HELD[key] -= 1
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    fh = path.open("w")
    try:
        try:
            fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise ExperimentError(f"environment '{lab.name}' is busy (another process holds its lock)",
                                  hint=f"wait for it to finish before {what} (or use a separate environment)") from exc
        _HELD[key] = 1
        yield
    finally:
        _HELD.pop(key, None)
        with contextlib.suppress(OSError):
            fcntl.flock(fh, fcntl.LOCK_UN)
        fh.close()


_HELD: dict[str, int] = {}


@contextlib.contextmanager
def sigterm_as_interrupt() -> Iterator[None]:
    """Route SIGTERM through the KeyboardInterrupt path so cleanup always runs."""
    if threading.current_thread() is not threading.main_thread():
        yield
        return

    def handler(signum: int, frame: Any) -> None:  # noqa: ARG001
        raise KeyboardInterrupt

    prev = signal.signal(signal.SIGTERM, handler)
    try:
        yield
    finally:
        signal.signal(signal.SIGTERM, prev)


def leftover_runs(lab: Lab) -> list[str]:
    """Run ids of KubeREP objects still present in the workload namespace."""
    kube = lab.kube
    if not kube.namespace_exists(WORKLOAD_NAMESPACE):
        return []
    runs: set[str] = set()
    for p in kube.core.list_namespaced_pod(WORKLOAD_NAMESPACE, label_selector=RUN_LABEL).items:
        runs.add((p.metadata.labels or {}).get(RUN_LABEL, "?"))
    for j in kube.batch.list_namespaced_job(WORKLOAD_NAMESPACE, label_selector=RUN_LABEL).items:
        runs.add((j.metadata.labels or {}).get(RUN_LABEL, "?"))
    return sorted(runs)


def _sha256_file(path: Path) -> str | None:
    try:
        return hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError:
        return None


def kuberep_revision() -> dict[str, Any]:
    from .lab import _version

    info: dict[str, Any] = {"version": _version()}
    pkg = Path(__file__).resolve().parent
    try:
        rev = subprocess.run(["git", "-C", str(pkg), "rev-parse", "HEAD"], capture_output=True, text=True,
                             timeout=5)
        if rev.returncode == 0:
            info["git_revision"] = rev.stdout.strip()
            dirty = subprocess.run(["git", "-C", str(pkg), "status", "--porcelain", "--", "."],
                                   capture_output=True, text=True, timeout=5)
            info["git_dirty"] = bool(dirty.stdout.strip())
    except (OSError, subprocess.SubprocessError):
        pass
    return info


def running_images(lab: Lab, namespaces: list[str]) -> dict[str, list[dict[str, str]]]:
    """Image references and resolved digests (imageID) of running pods per namespace."""
    out: dict[str, list[dict[str, str]]] = {}
    for ns in namespaces:
        try:
            pods = lab.kube.core.list_namespaced_pod(ns).items
        except Exception:  # noqa: BLE001
            continue
        seen = {}
        for p in pods:
            for cs in (p.status.container_statuses or []) if p.status else []:
                seen[cs.image] = cs.image_id or ""
        out[ns] = [{"image": k, "image_id": v} for k, v in sorted(seen.items())]
    return out


def node_images(lab: Lab) -> list[dict[str, str]]:
    if lab.backend_name not in ("kind", "hybrid"):
        return []
    proc = tools.run(["docker", "ps", "-a", "--filter", f"label=io.x-k8s.kind.cluster={lab.state.cluster_name}",
                      "--format", "{{.Names}} {{.Image}}"], check=False, quiet=True)
    rows = []
    for line in proc.stdout.splitlines():
        name, _, image = line.partition(" ")
        insp = tools.run(["docker", "image", "inspect", "--format", "{{json .RepoDigests}}", image],
                         check=False, quiet=True)
        rows.append({"node": name, "image": image, "repo_digests": insp.stdout.strip()})
    return rows


def kwok_stage_checksums() -> dict[str, str | None]:
    from .backends.hybrid import VENDOR

    return {f.name: _sha256_file(f) for f in sorted(VENDOR.glob("*.yaml"))}


def resolve_collectors(lab: Lab, requested: list[str] | None) -> list[str]:
    names = requested if requested is not None else (lab.profile.spec.collectors or DEFAULT_COLLECTORS)
    unknown = validate_collectors(names)
    if unknown:
        raise ConfigError(f"unknown collector(s) {unknown}", hint=f"available: {', '.join(sorted(COLLECTORS))}")
    return list(dict.fromkeys(list(names) + ["node-inventory"]))


def execute(
    lab: Lab,
    scenario: str,
    *,
    seed: int | None = None,
    parameters: dict[str, Any] | None = None,
    smoke: bool = False,
    timeout: float | None = None,
    workload_source: str = "synthetic",
    trace: str | None = None,
    workload_file: str | None = None,
    reset_before_run: bool = False,
    name: str | None = None,
    collectors: list[str] | None = None,
    experiment: dict[str, Any] | None = None,
) -> ExperimentResult:
    sc = lab.catalog.scenario(scenario)
    missing = set(sc.spec.requires_capabilities) - lab.capabilities
    if missing:
        raise CapabilityError(
            f"scenario '{scenario}' requires {sorted(m.value for m in missing)}, which backend "
            f"'{lab.backend_name}' does not provide",
            hint="e.g. real network measurements need real containers (kind/hybrid), not KWOK-only",
        )
    prof = lab.profile.spec
    # K-CODE-14: profile policy is enforced, not only declared.
    if prof.scenarios and scenario not in prof.scenarios:
        raise ConfigError(f"scenario '{scenario}' is not part of profile '{lab.profile.metadata.name}'",
                          hint=f"profile scenarios: {', '.join(prof.scenarios)}")
    params = sc.resolve_parameters(parameters, smoke=smoke)
    workload_source, trace = lab._resolve_trace(sc, params, workload_source, trace)
    if sc.spec.type == "batch" and prof.workload_sources and workload_source not in prof.workload_sources:
        raise ConfigError(f"workload source '{workload_source}' is not supported by profile "
                          f"'{lab.profile.metadata.name}'", hint=f"supported: {', '.join(prof.workload_sources)}")
    for c in sc.spec.requires_components:
        if c not in lab.state.components:
            raise ConfigError(f"scenario '{scenario}' requires component '{c}'", hint=f"kuberep component install {c}")
    runner_cls = RUNNERS.get(sc.spec.type)
    if runner_cls is None:
        raise ConfigError(f"no runner for scenario type '{sc.spec.type}'")
    collector_names = resolve_collectors(lab, collectors)
    if seed is None:
        seed = secrets.randbelow(2**31)
        log.warning("no seed given; using generated seed %d (recorded in the results)", seed)

    with env_lock(lab), sigterm_as_interrupt():
        if sc.spec.type == "batch" and not lab.state.stack:
            lab.use_scheduling_stack(lab.profile.spec.scheduling_stack or "default")
        if reset_before_run:
            lab.reset()
        else:
            left = leftover_runs(lab)
            if left:
                raise ExperimentError(
                    f"objects of earlier run(s) {left[:3]} are still in namespace {WORKLOAD_NAMESPACE}",
                    hint="run `kuberep reset` (or pass --reset / reset_before_run=True) so they cannot "
                    "contaminate this experiment")
        lab.kube.ensure_namespace(WORKLOAD_NAMESPACE)
        reanchor()  # one clock domain per run, robust to host sleep in long-lived processes
        run_id = new_run_id(name or scenario)
        art = ArtifactWriter(lab.results_dir, run_id)
        tools.set_journal(art.path("commands.jsonl"))
        stack = get_stack(lab.state.stack) if lab.state.stack else None
        timeout_s = float(timeout or sc.spec.timeout)
        ctx = RunContext(
            kube=lab.kube, scenario=sc, params=params, seed=seed, run_id=run_id, namespace=WORKLOAD_NAMESPACE,
            timeout=timeout_s, capabilities=lab.capabilities, topology=lab.topology, artifacts=art, stack=stack,
            env_dir=lab.state.dir, workload_source=workload_source, trace=trace, workload_file=workload_file,
            deployed=lab.state.deployed, backend=lab.backend,
        )
        effective = {
            "kuberep": kuberep_revision(),
            "environment": {"name": lab.name, "backend": lab.backend_name,
                            "kubernetes_version_requested": lab.kubernetes_version},  # server: environment.json
            "profile": lab.profile.model_dump(mode="json"),
            "topology_resolved": lab.topology.model_dump(mode="json"),
            "scheduling": {"stack": lab.state.stack, "switch_strategy": getattr(lab, "_last_switch", None),
                           "switch_check": getattr(lab, "_switch_check", None)},
            "scenario": {"name": sc.metadata.name, "type": sc.spec.type, "smoke": smoke,
                         "parameters_resolved": params, "timeout_s": timeout_s},
            "workload": {"source": workload_source, "trace": trace, "file": workload_file, "seed": seed},
            "collectors": collector_names,
            "reset_before_run": reset_before_run,
            "experiment_input": experiment,
        }
        # K-CODE-12: a canonical input record, identical for the Python API and the CLI (which attaches to
        # the env with an inline profile): no descriptive metadata, the profile's topology reference or the
        # requested version - the resolved topology and the actual server version instead.
        try:
            server_version = lab.kube.server_version()
        except Exception:  # noqa: BLE001 - recorded as unknown
            server_version = None
        fingerprint_src = {
            "backend": lab.backend_name, "kubernetes_server": server_version,
            "profile_components": sorted(lab.profile.spec.components),
            "topology_resolved": effective["topology_resolved"], "scenario": effective["scenario"],
            "workload": effective["workload"], "collectors": sorted(collector_names),
        }
        inputs_fingerprint = hashlib.sha256(json.dumps(fingerprint_src, sort_keys=True, default=str).encode()
                                            ).hexdigest()
        art.yaml("effective-config.yaml", effective)
        _write_context(lab, art, sc.metadata.name)

        runner = runner_cls()
        started = time.time()
        result = ExperimentResult(id=run_id, name=name or scenario, scenario=scenario,
                                  profile=lab.profile.metadata.name, stack=lab.state.stack,
                                  status="failed", started=started, ended=started)
        result.inputs = {"seed": seed, "parameters": params, "inputs_fingerprint": inputs_fingerprint,
                         "switch_strategy": getattr(lab, "_last_switch", None),
                         "workload_source": workload_source, "trace": trace, "workload_file": workload_file}
        active_collectors = [COLLECTORS[n]() for n in collector_names]
        interrupted = False
        run_objects: set[str] | None = None
        try:
            for c in active_collectors:
                c.start(ctx)
            out = runner.run(ctx)
            result.status, result.metrics, result.error = out.status, out.metrics, out.error
            result.semantic_notes, result.limitations = out.semantic_notes, out.limitations
            result.inputs.update(out.inputs)
            result.details = out.details
            if "run_objects" in out.details:
                run_objects = set(out.details.pop("run_objects"))
        except KeyboardInterrupt:
            interrupted = True
            result.status, result.error = "interrupted", "interrupted (SIGINT/SIGTERM)"
        except (ExperimentTimeout, TimeoutError) as exc:
            result.status, result.error = "timeout", str(exc) or "timed out"
        except KubeREPError as exc:
            result.status, result.error = "failed", str(exc)
        except Exception as exc:  # noqa: BLE001 - never return fabricated success
            log.debug("runner crashed", exc_info=True)
            result.status, result.error = "failed", f"{type(exc).__name__}: {exc}"
        finally:
            for c in active_collectors:
                try:
                    have = {m.name for m in result.metrics}
                    result.metrics += [m for m in c.stop(ctx, run_objects) if m.name not in have]
                except Exception as exc:  # noqa: BLE001
                    result.limitations.append(f"collector {c.NAME} failed: {exc}")
            result.ended = time.time()
            if result.status != "succeeded":
                try:
                    lab.kube.dump_diagnostics(art.dir / "diagnostics", namespaces=[WORKLOAD_NAMESPACE])
                except Exception as exc:  # noqa: BLE001
                    log.warning("diagnostics collection failed: %s", exc)
            try:
                info = runner.cleanup(ctx) or {}
                result.details["cleanup"] = info
                if info.get("pods_remaining", 0) > 0:
                    result.limitations.append(f"cleanup left {info['pods_remaining']} pod(s) after "
                                              f"{info.get('cleanup_seconds')}s; run `kuberep reset` before the next run")
            except Exception as exc:  # noqa: BLE001
                result.limitations.append(f"cleanup failed: {exc}")
            result.inputs["nondeterminism"] = NONDETERMINISM
            result.inputs["clock"] = anchor()
            art.metrics(result.metrics)
            art.finalize(result)
            tools.set_journal(lab.state.dir / "commands.jsonl")
    if interrupted:
        raise KeyboardInterrupt
    return result


def _write_context(lab: Lab, art: ArtifactWriter, scenario: str) -> None:
    from .topology import summarize

    kube = lab.kube
    art.json("environment.json", {
        "host": host_info(), "backend": lab.backend.describe(), "kubernetes_server": kube.server_version(),
        "tools": {t: tools.tool_version(t) for t in ("kind", "kwokctl", "kubectl", "helm", "docker")},
        "environment": lab.name, "node_images": node_images(lab),
    })
    comps: dict[str, Any] = {}
    namespaces = ["kube-system"]
    catalog_entries = {}
    for c in lab.state.components:
        spec = lab.catalog.component(c).spec
        comps[c] = {"version": spec.version, "upstream": spec.upstream,
                    "install": spec.install.model_dump(exclude_defaults=True), "catalog_images": spec.images}
        if spec.namespace:
            namespaces.append(spec.namespace)
        catalog_entries[f"Component/{c}"] = lab.catalog.sources.get(f"Component/{c}")
    for kind, nm in (("Profile", lab.profile.metadata.name), ("Scenario", scenario)):
        catalog_entries[f"{kind}/{nm}"] = lab.catalog.sources.get(f"{kind}/{nm}")
    paths = getattr(lab.catalog, "paths", {})
    art.json("dependency-versions.json", {
        "kuberep": kuberep_revision(),
        "components": comps,
        "running_images": running_images(lab, namespaces),
        "kwok_vendored_stages_sha256": kwok_stage_checksums() if lab.backend_name in ("kwok", "hybrid") else {},
        "catalog_entries": {k: {"source": v, "sha256": _sha256_file(Path(paths[k])) if k in paths else None}
                            for k, v in catalog_entries.items()},
        "deployed": lab.state.deployed,
    })
    art.yaml("topology.yaml", {"pools": summarize(lab.topology)})
