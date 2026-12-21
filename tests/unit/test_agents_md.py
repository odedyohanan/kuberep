"""The root AGENTS.md (contributor guide) must not go stale: its make targets, paths and doc sections exist."""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
TEXT = (ROOT / "AGENTS.md").read_text()


def test_short_and_claude_md_points_at_it() -> None:
    assert len(TEXT.splitlines()) <= 45
    assert (ROOT / "CLAUDE.md").read_text().strip() == "@AGENTS.md"


def test_every_make_target_exists() -> None:
    targets = set(re.findall(r"^([a-z]+):", (ROOT / "Makefile").read_text(), re.M))
    named = set(re.findall(r"`make ([a-z ]+)`", TEXT))
    words = {w for n in named for w in n.split()}
    assert words and words <= targets, words - targets


def test_every_path_exists() -> None:
    skip = TEXT.split("**Do not read**")[1].split("\n\n")[0]  # paths that may be absent (gitignored)
    body = TEXT.replace(skip, "")
    paths = [p for p in re.findall(r"`([^`\s]+)`", body)
             if ("/" in p or p.endswith((".py", ".md"))) and not re.search(r"[<*=@]", p)]
    assert len(paths) > 20
    missing = [p for p in paths if not any((base / p.rstrip("/")).exists()
                                           for base in (ROOT, ROOT / "src" / "kuberep"))]
    assert not missing


def test_every_extending_section_exists() -> None:
    headings = set(re.findall(r"^#+ (.+)$", (ROOT / "docs" / "extending.md").read_text(), re.M))
    named = re.findall(r'"([A-Z][^"]+)"', TEXT)
    assert len(named) >= 6
    assert set(named) <= headings, set(named) - headings
