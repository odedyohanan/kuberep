"""Comparison of experiment results across scheduling stacks (or other variants)."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .results import ExperimentResult
from .scheduling import get_stack

KEY_METRICS = [
    "jobs_submitted", "jobs_started", "jobs_completed", "jobs_pending_at_end", "partial_placements_at_end",
    "queue_wait_s", "admission_wait_s", "pod_scheduling_latency_s", "placement_span_s", "makespan_s",
    "nodes_used", "gpu_allocation_ratio_peak", "gpu_fragmentation_at_peak", "gpu_stranded_at_peak",
]


@dataclass
class Comparison:
    results: list[ExperimentResult]
    strategy: str = "in-place"

    def comparable_inputs(self) -> tuple[bool, list[str]]:
        """Inputs must be identical for a fair comparison: same workload checksum & topology."""
        problems = []
        sums = {r.inputs.get("workload_checksum") for r in self.results}
        if len(sums) > 1:
            problems.append(f"workload checksums differ across runs: {sorted(map(str, sums))}")
        seeds = {r.inputs.get("seed") for r in self.results}
        if len(seeds) > 1:
            problems.append(f"seeds differ: {seeds}")
        return (not problems, problems)

    def table(self) -> list[dict[str, Any]]:
        rows = []
        for name in KEY_METRICS:
            row: dict[str, Any] = {"metric": name}
            prov = set()
            for r in self.results:
                m = r.metric(name)
                if m is None:
                    row[r.stack or r.name] = None
                    continue
                v = m.value
                if isinstance(v, dict) and "p50" in v:
                    v = {"p50": v["p50"], "p95": v["p95"], "max": v["max"], "n": v["count"]}
                row[r.stack or r.name] = v
                prov.add(m.provenance)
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
            "runs": [{"stack": r.stack, "id": r.id, "status": r.status, "directory": str(r.directory)}
                     for r in self.results],
            "metrics": self.table(),
            "stack_semantics": self.semantics(),
        }

    def report(self) -> str:
        d = self.to_dict()
        cols = [r.stack or r.name for r in self.results]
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
            return "n/a" if v is None else json.dumps(v) if isinstance(v, dict) else str(v)

        for row in d["metrics"]:
            lines.append(f"| {row['metric']} | " + " | ".join(fmt(row.get(c)) for c in cols) + f" | {row['provenance']} |")
        lines += ["", "## Semantic differences between stacks", ""]
        for stack, notes in d["stack_semantics"].items():
            lines.append(f"### {stack}")
            lines += [f"- {n}" for n in notes] + [""]
        lines += ["Metric definitions are identical across stacks (see docs/architecture/metrics.md). "
                  "Different outcomes reflect different semantics (gang scheduling, admission, queueing) "
                  "and are expected; they are not ranked.", ""]
        return "\n".join(lines)

    def export(self, directory: str | Path) -> Path:
        out = Path(directory)
        out.mkdir(parents=True, exist_ok=True)
        (out / "comparison.json").write_text(json.dumps(self.to_dict(), indent=2, default=str))
        (out / "comparison.md").write_text(self.report())
        return out

    def summary(self) -> str:
        return self.report()
