"""Metrics from agent session transcripts (Claude Code JSONL) for the inner-loop benchmark.

    python benchmarks/inner-loop/analyze.py T1.jsonl [T2.jsonl ...] [--json]

Per transcript: tokens, tool calls and failures split into ``env`` and ``code``, the environment's
share of tool text (a proxy for its share of context tokens), wall time and time spent in ``env``
commands. See README.md for the definitions.
"""

from __future__ import annotations

import argparse
import json
import re
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

ENV_COMMAND = re.compile(r"\b(kind|kubectl|kuberep|docker|helm|kwokctl|colima)\b")
SETUP_STEP = re.compile(r"^\s*(export\s|cd\s)")


def shown(command: str, limit: int = 160) -> str:
    """The command without the session's ``export ...; cd ...`` prefix, first line, ``limit`` chars."""
    lines = [line for line in command.strip().splitlines() if line.strip()]
    for i, line in enumerate(lines):
        steps = [s.strip() for s in re.split(r"\s*(?:&&|;)\s*", line)]
        while steps and SETUP_STEP.match(steps[0]):
            steps.pop(0)
        if steps or i == len(lines) - 1:
            return " && ".join(steps or [line.strip()])[:limit]
    return ""


@dataclass
class Metrics:
    name: str
    turns: int = 0
    tokens_in: int = 0  # fresh input + cache writes + cache reads, summed over turns
    cache_read: int = 0
    output: int = 0
    final_context: int = 0
    calls: dict[str, int] = field(default_factory=lambda: {"env": 0, "code": 0})
    failed: dict[str, int] = field(default_factory=lambda: {"env": 0, "code": 0})
    chars: dict[str, int] = field(default_factory=lambda: {"env": 0, "code": 0})
    env_wait_s: float = 0.0
    wall_s: float = 0.0
    commands: list[str] = field(default_factory=list)  # env commands, in order (first line, 160 chars)

    @property
    def env_share(self) -> float:
        total = self.chars["env"] + self.chars["code"]
        return self.chars["env"] / total if total else 0.0

    def row(self) -> dict[str, Any]:
        return {**{k: v for k, v in asdict(self).items() if k != "commands"},
                "env_share": round(self.env_share, 3), "env_commands": len(self.commands)}


# A command that starts by reading or inspecting files is code work, even if it also runs, say,
# `docker ps` at the end: agents batch several steps into one call.
READ_FIRST = {"cat", "ls", "find", "git", "head", "tail", "sed", "grep", "rg", "echo", "wc", "diff", "tree"}


def category(tool: str, args: dict[str, Any]) -> str:
    if tool != "Bash":
        return "code"
    real = shown(str(args.get("command", "")), limit=100_000)
    words = real.split()
    if words and words[0] in READ_FIRST:
        return "code"
    return "env" if ENV_COMMAND.search(real) else "code"


def _ts(entry: dict[str, Any]) -> float | None:
    raw = entry.get("timestamp")
    if not raw:
        return None
    return datetime.fromisoformat(str(raw).replace("Z", "+00:00")).timestamp()


def _text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "".join(c.get("text", "") if isinstance(c, dict) else str(c) for c in content)
    return "" if content is None else str(content)


def analyze(lines: list[str], name: str = "session") -> Metrics:
    m = Metrics(name=name)
    usage: dict[str, dict[str, int]] = {}  # message id -> usage (a message spans several lines)
    pending: dict[str, tuple[str, float | None]] = {}  # tool_use id -> (category, start time)
    times: list[float] = []
    last_id = None
    for line in lines:
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        if not isinstance(entry, dict) or entry.get("type") not in ("assistant", "user"):
            continue
        t = _ts(entry)
        if t is not None:
            times.append(t)
        msg = entry.get("message") or {}
        content = msg.get("content")
        if entry["type"] == "assistant":
            mid = msg.get("id") or f"line{len(usage)}"
            usage[mid] = msg.get("usage") or {}
            last_id = mid
            for c in content if isinstance(content, list) else []:
                if not isinstance(c, dict) or c.get("type") != "tool_use":
                    continue
                args = c.get("input") or {}
                cat = category(str(c.get("name")), args)
                m.calls[cat] += 1
                m.chars[cat] += len(json.dumps(args))
                pending[str(c.get("id"))] = (cat, t)
                if cat == "env":
                    m.commands.append(shown(str(args.get("command", ""))))
        else:
            for c in content if isinstance(content, list) else []:
                if not isinstance(c, dict) or c.get("type") != "tool_result":
                    continue
                cat, start = pending.pop(str(c.get("tool_use_id")), ("code", None))
                m.chars[cat] += len(_text(c.get("content")))
                if c.get("is_error"):
                    m.failed[cat] += 1
                if cat == "env" and start is not None and t is not None:
                    m.env_wait_s += max(0.0, t - start)
    m.turns = len(usage)
    for u in usage.values():
        m.tokens_in += sum(int(u.get(k) or 0) for k in
                           ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens"))
        m.cache_read += int(u.get("cache_read_input_tokens") or 0)
        m.output += int(u.get("output_tokens") or 0)
    if last_id:
        u = usage[last_id]
        m.final_context = sum(int(u.get(k) or 0) for k in
                              ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens"))
    if times:
        m.wall_s = round(max(times) - min(times), 1)
    m.env_wait_s = round(m.env_wait_s, 1)
    return m


def total(ms: list[Metrics]) -> Metrics:
    t = Metrics(name="total")
    for m in ms:
        t.turns += m.turns
        t.tokens_in += m.tokens_in
        t.cache_read += m.cache_read
        t.output += m.output
        t.final_context = max(t.final_context, m.final_context)
        for k in ("env", "code"):
            t.calls[k] += m.calls[k]
            t.failed[k] += m.failed[k]
            t.chars[k] += m.chars[k]
        t.env_wait_s = round(t.env_wait_s + m.env_wait_s, 1)
        t.wall_s = round(t.wall_s + m.wall_s, 1)
        t.commands += m.commands
    return t


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("transcripts", nargs="+", type=Path)
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--commands", action="store_true", help="also list each session's env commands")
    a = ap.parse_args()
    ms = [analyze(p.read_text().splitlines(), p.stem) for p in a.transcripts]
    rows = [m.row() for m in [*ms, total(ms)]]
    if a.json:
        print(json.dumps(rows, indent=1))
        return
    print(f"{'session':<18}{'turns':>6}{'tokens_in':>11}{'output':>8}{'ctx':>8}{'env/code calls':>16}"
          f"{'failed':>8}{'env share':>10}{'env wait':>9}{'wall':>7}")
    for r in rows:
        print(f"{r['name']:<18}{r['turns']:>6}{r['tokens_in']:>11}{r['output']:>8}{r['final_context']:>8}"
              f"{r['calls']['env']:>9}/{r['calls']['code']:<6}{r['failed']['env']:>4}/{r['failed']['code']:<3}"
              f"{r['env_share']:>10.0%}{r['env_wait_s']:>8.0f}s{r['wall_s']:>6.0f}s")
    if a.commands:
        for m in ms:
            print(f"\n{m.name}:")
            for c in m.commands:
                print(f"  {c}")


if __name__ == "__main__":
    main()
