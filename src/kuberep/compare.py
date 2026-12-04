"""Comparison of experiment results across scheduling stacks (or other variants)."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .results import ExperimentResult
from .scheduling import get_stack
from .tools import redact

KEY_METRICS = [
    "jobs_submitted", "jobs_started", "jobs_completed", "jobs_failed", "jobs_pending_at_end",
    "partial_placements_at_end", "pods_preempted", "queue_wait_s", "admission_wait_s", "pod_scheduling_latency_s",
    "placement_span_s", "makespan_s", "nodes_used", "submission_lag_s", "gpu_allocation_ratio_peak",
    "gpu_fragmentation_at_peak", "gpu_fragmentation_mean_while_pending", "gpu_stranded_at_peak",
]

# Where a metric means something different per stack, say so next to the numbers.
METRIC_CAVEATS = {
    "queue_wait_s": "submit -> all replicas bound. Includes admission (Kueue), gang waiting (Volcano) and "
                    "scheduler queueing (all). `censored` = jobs never started; compare lower_bound when non-zero.",
    "admission_wait_s": "only defined for stacks with an admission layer (Kueue); n/a elsewhere by design.",
    "pod_scheduling_latency_s": "pod creation -> bind. Under Kueue pods exist only after admission and under "
                                "Volcano only after the job controller creates them, so this excludes queueing.",
    "partial_placements_at_end": "gang schedulers (Volcano with minAvailable) should show 0; the default stack may "
                                 "place jobs partially.",
    "gpu_fragmentation_at_peak": "derived from requests vs advertised capacity against the smallest pending GPU "
                                 "request; pending demand is counted per job, so suspended Kueue jobs count.",
}


@dataclass
class Comparison:
    results: list[ExperimentResult]
    strategy: str = "in-place"

    def comparable_inputs(self) -> tuple[bool, list[str]]:
        """Inputs must be identical for a fair comparison: same workload checksum and the same
        resolved effective configuration (topology, scenario parameters, backend) apart from the stack."""
        problems = []
        sums = {r.inputs.get("workload_checksum") for r in self.results}
        if len(sums) > 1:
            problems.append(f"workload checksums differ across runs: {sorted(map(str, sums))}")
        fps = {r.inputs.get("inputs_fingerprint") for r in self.results}
        if len(fps) > 1:
            problems.append("effective configurations differ beyond the scheduling stack (inputs_fingerprint)")
        seeds = {r.inputs.get("seed") for r in self.results}
        if len(seeds) > 1:
            problems.append(f"seeds differ: {seeds}")
        bad = [f"{r.stack}={r.status}" for r in self.results if not r.ok]
        if bad:
            problems.append(f"non-successful runs (numbers are partial): {', '.join(bad)}")
        return (not problems, problems)

    def _col(self, r: ExperimentResult) -> str:
        label = r.stack or r.name
        if sum(1 for x in self.results if (x.stack or x.name) == label) > 1:
            label = f"{label}#{r.id[-6:]}"
        return label if r.ok else f"{label} ({r.status})"

    def table(self) -> list[dict[str, Any]]:
        rows = []
        for name in KEY_METRICS:
            row: dict[str, Any] = {"metric": name}
            prov = set()
            for r in self.results:
                m = r.metric(name)
                if m is None:
                    row[self._col(r)] = None
                    continue
                v = m.value
                if isinstance(v, dict) and "p50" in v:
                    v = {"p50": v["p50"], "p95": v["p95"], "max": v["max"], "n": v["count"],
                         **({"censored": v["censored"]} if v.get("censored") else {})}
                row[self._col(r)] = v
                prov.add(m.provenance)
            if name in METRIC_CAVEATS:
                row["caveat"] = METRIC_CAVEATS[name]
            row["provenance"] = ",".join(sorted(prov))
            rows.append(row)
        return rows

    def semantics(self) -> dict[str, list[str]]:
        return {r.stack or r.name: get_stack(r.stack).SEMANTICS if r.stack else [] for r in self.results}

    def to_dict(self) -> dict[str, Any]:
        ok, problems = self.comparable_inputs()
        return {
            "switch_strategy": self.strategy,
            "inputs_comparable": ok,
            "input_problems": problems,
            "runs": [{"stack": r.stack, "id": r.id, "status": r.status,
                      "inputs_fingerprint": r.inputs.get("inputs_fingerprint"),
                      "directory": redact(str(r.directory))} for r in self.results],
            "metrics": self.table(),
            "stack_semantics": self.semantics(),
        }

    def report(self) -> str:
        d = self.to_dict()
        cols = [self._col(r) for r in self.results]
        lines = ["# Scheduling stack comparison", "",
                 f"- switch strategy: `{self.strategy}`",
                 f"- identical workload inputs: **{d['inputs_comparable']}** "
                 f"(checksum `{self.results[0].inputs.get('workload_checksum', '?')[:16]}...`)" if self.results else ""]
        for p in d["input_problems"]:
            lines.append(f"- WARNING: {p}")
        lines += ["", "| metric | " + " | ".join(cols) + " | provenance |", "|---" * (len(cols) + 2) + "|"]

        def fmt(v: Any) -> str:
            if isinstance(v, dict) and "p50" in v:
                return f"p50 {v['p50']} / p95 {v['p95']} / max {v['max']} (n={v['n']})"
            if isinstance(v, dict) and "p50" in v:
                c = f", censored {v['censored']}" if v.get("censored") else ""
                return f"p50 {v['p50']} / p95 {v['p95']} / max {v['max']} (n={v['n']}{c})"
            return "n/a" if v is None else json.dumps(v) if isinstance(v, dict) else str(v)

        for row in d["metrics"]:
            lines.append(f"| {row['metric']} | " + " | ".join(fmt(row.get(c)) for c in cols) + f" | {row['provenance']} |")
        lines += ["", "## Semantic differences between stacks", ""]
        for stack, notes in d["stack_semantics"].items():
            lines.append(f"### {stack}")
            lines += [f"- {n}" for n in notes] + [""]
        caveats = [f"- `{r['metric']}`: {r['caveat']}" for r in d["metrics"] if r.get("caveat")]
        lines += ["## Metric caveats", ""] + caveats + ["",
                  "Metrics are computed by the same code for every stack, but the stacks have different semantics "
                  "(gang scheduling, admission, queueing): different outcomes are expected and are not ranked.", ""]
        return "\n".join(lines)

    def export(self, directory: str | Path) -> Path:
        out = Path(directory)
        out.mkdir(parents=True, exist_ok=True)
        (out / "comparison.json").write_text(redact(json.dumps(self.to_dict(), indent=2, default=str)))
        (out / "comparison.md").write_text(redact(self.report()))
        return out

    def summary(self) -> str:
        return self.report()
