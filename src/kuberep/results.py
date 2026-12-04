"""Experiment results and the on-disk artifact directory.

results/<experiment-id>/
  manifest.json            index of files + schema version
  effective-config.yaml    fully resolved experiment/profile/scenario parameters
  environment.json         host platform, tool versions, Kubernetes server version
  dependency-versions.json components, chart/manifest versions, images
  topology.yaml            resolved topology + actual node inventory
  workload.jsonl           exact workload inputs (one job per line) + workload-meta.json
  events.jsonl             Kubernetes events from the workload namespace
  pods.jsonl / jobs.csv    raw per-pod observations and per-job lifecycle
  metrics.json/.csv        metrics with provenance
  summary.json / report.md machine- and human-readable summaries
  commands.jsonl           every external command KubeREP executed
  diagnostics/             collected on failure (nodes, pods, events, logs)
"""

from __future__ import annotations

import csv
import io
import json
import platform
import re
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from .errors import ExperimentError
from .observe.metrics import Metric
from .tools import redact

SCHEMA_VERSION = "kuberep.dev/result/v1alpha1"


def new_run_id(name: str) -> str:
    safe = re.sub(r"[^A-Za-z0-9_.-]+", "-", name).strip(".-")[:30] or "run"  # no path components (J-SEC-06)
    return f"{time.strftime('%Y%m%d-%H%M%S')}-{safe}-{uuid.uuid4().hex[:6]}"


def host_info() -> dict[str, Any]:
    return {
        "os": platform.system(),
        "os_release": platform.release(),
        "machine": platform.machine(),
        "python": platform.python_version(),
    }


@dataclass
class ExperimentResult:
    id: str
    name: str
    scenario: str
    profile: str
    stack: str | None
    status: str  # succeeded | incomplete | failed | timeout | interrupted
    started: float
    ended: float
    metrics: list[Metric] = field(default_factory=list)
    semantic_notes: list[str] = field(default_factory=list)
    limitations: list[str] = field(default_factory=list)
    error: str | None = None
    directory: Path | None = None
    inputs: dict[str, Any] = field(default_factory=dict)  # seed, workload checksum, parameters
    details: dict[str, Any] = field(default_factory=dict)

    # ------------------------------------------------------------ access
    def metric(self, name: str) -> Metric | None:
        return next((m for m in self.metrics if m.name == name), None)

    def value(self, name: str) -> Any:
        m = self.metric(name)
        return m.value if m else None

    @property
    def ok(self) -> bool:
        return self.status == "succeeded"

    def assert_success(self) -> ExperimentResult:
        if not self.ok:
            raise ExperimentError(f"experiment {self.id} {self.status}: {self.error or ''}".strip(),
                                  hint=f"details: {redact(str(self.directory))}/report.md" if self.directory else None)
        return self

    def summary_dict(self) -> dict[str, Any]:
        return {
            "schema": SCHEMA_VERSION,
            "id": self.id,
            "name": self.name,
            "scenario": self.scenario,
            "profile": self.profile,
            "stack": self.stack,
            "status": self.status,
            "error": self.error,
            "duration_s": round(self.ended - self.started, 3),
            "inputs": self.inputs,
            "metrics": [m.model_dump(exclude_none=True) for m in self.metrics],
            "semantic_notes": self.semantic_notes,
            "limitations": self.limitations,
            # K-CODE-13: cleanup timing, switch checks etc.; bulky per-job rows live in jobs.csv
            "details": {k: v for k, v in (self.details or {}).items() if k not in ("jobs", "per_job", "run_objects")},
            "directory": str(self.directory) if self.directory else None,
        }

    def summary(self) -> str:
        lines = [
            f"experiment {self.id}",
            f"  scenario={self.scenario} profile={self.profile} stack={self.stack or '-'} status={self.status}",
        ]
        if self.error:
            lines.append(f"  error: {self.error}")
        for m in self.metrics:
            v = m.value
            if isinstance(v, dict) and "p50" in v:
                v = f"p50={v['p50']} p95={v['p95']} max={v['max']} (n={v['count']})"
            lines.append(f"  {m.name:<34} {v!s:<48} {m.unit:<5} [{m.provenance}]")
        if self.directory:
            lines.append(f"  artifacts: {self.directory}")
        return "\n".join(lines)


class ArtifactWriter:
    def __init__(self, base: Path, run_id: str) -> None:
        self.dir = Path(base) / run_id
        self.dir.mkdir(parents=True, exist_ok=True)
        self.files: list[str] = []

    def path(self, name: str) -> Path:
        p = self.dir / name
        p.parent.mkdir(parents=True, exist_ok=True)
        if name not in self.files:
            self.files.append(name)
        return p

    def json(self, name: str, data: Any) -> None:
        self.path(name).write_text(redact(json.dumps(data, indent=2, sort_keys=True, default=str)))

    def yaml(self, name: str, data: Any) -> None:
        self.path(name).write_text(redact(yaml.safe_dump(data, sort_keys=False, default_flow_style=False)))

    def jsonl(self, name: str, rows: list[dict[str, Any]]) -> None:
        self.path(name).write_text(redact("".join(json.dumps(r, sort_keys=True, default=str) + "\n" for r in rows)))

    def text(self, name: str, text: str) -> None:
        self.path(name).write_text(redact(text))

    def csv(self, name: str, rows: list[dict[str, Any]]) -> None:
        if not rows:
            self.text(name, "")
            return
        keys: list[str] = []
        for r in rows:
            for k in r:
                if k not in keys:
                    keys.append(k)
        buf = io.StringIO()
        w = csv.DictWriter(buf, fieldnames=keys)
        w.writeheader()
        for r in rows:
            w.writerow({k: json.dumps(v) if isinstance(v, dict | list) else v for k, v in r.items()})
        self.text(name, buf.getvalue())

    def metrics(self, metrics: list[Metric]) -> None:
        self.json("metrics.json", [m.model_dump(exclude_none=True) for m in metrics])
        rows = []
        for m in metrics:
            if isinstance(m.value, dict) and "p50" in m.value:
                for k, v in m.value.items():
                    rows.append({"metric": f"{m.name}.{k}", "value": v, "unit": m.unit,
                                 "provenance": m.provenance, "source": m.source})
            else:
                rows.append({"metric": m.name, "value": m.value, "unit": m.unit,
                             "provenance": m.provenance, "source": m.source})
        self.csv("metrics.csv", rows)

    def finalize(self, result: ExperimentResult) -> None:
        result.directory = self.dir
        self.json("summary.json", result.summary_dict())
        self.text("report.md", render_report(result))
        self.json("manifest.json", {"schema": SCHEMA_VERSION, "id": result.id, "files": sorted(self.files)})


def render_report(r: ExperimentResult) -> str:
    out = [f"# Experiment report: {r.name}", "",
           f"- id: `{r.id}`", f"- scenario: `{r.scenario}`", f"- profile: `{r.profile}`",
           f"- scheduling stack: `{r.stack or '-'}`", f"- status: **{r.status}**",
           f"- duration: {r.ended - r.started:.1f}s"]
    if r.error:
        out += ["", "## Error", "", "```", r.error, "```"]
    if r.inputs:
        out += ["", "## Inputs (deterministic)", "", "```json", json.dumps(r.inputs, indent=2, default=str), "```"]
    out += ["", "## Metrics", "", "| metric | value | unit | provenance | source |", "|---|---|---|---|---|"]
    for m in r.metrics:
        v = m.value
        if isinstance(v, dict) and "p50" in v:
            v = f"p50={v['p50']} p95={v['p95']} p99={v['p99']} max={v['max']} n={v['count']}"
        elif v is None:
            v = f"n/a ({m.reason})" if m.reason else "n/a"
        out.append(f"| {m.name} | {v} | {m.unit} | {m.provenance} | {m.source} |")
    if r.semantic_notes:
        out += ["", "## Semantic notes", ""] + [f"- {n}" for n in r.semantic_notes]
    if r.limitations:
        out += ["", "## Limitations", ""] + [f"- {n}" for n in r.limitations]
    out += ["", "Provenance legend: measured = observed from the running system; derived = computed from "
            "requests/capacity or other measurements; simulated = produced by KWOK; unavailable = not "
            "observable here.", ""]
    return "\n".join(out)
