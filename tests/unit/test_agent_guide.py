"""`kuberep agent-guide`: short, and the shipped skill and AGENTS.md block carry the same text."""

from __future__ import annotations

from pathlib import Path

from typer.testing import CliRunner

ROOT = Path(__file__).resolve().parents[2]
GUIDE = ROOT / "src" / "kuberep" / "agent_guide.md"
OPERATOR = ROOT / "src" / "kuberep" / "agent_guide_operator.md"


def test_cli_prints_the_guide() -> None:
    from kuberep.cli import app

    res = CliRunner().invoke(app, ["agent-guide"])
    assert res.exit_code == 0
    assert res.output.strip() == GUIDE.read_text().strip()


def test_guide_is_at_most_60_lines() -> None:
    assert len(GUIDE.read_text().splitlines()) <= 60


def test_skill_and_agents_block_match_the_guide() -> None:
    guide = GUIDE.read_text()
    skill = (ROOT / "integrations" / "claude-code" / "skills" / "kuberep" / "SKILL.md").read_text()
    assert skill.startswith("---\nname: kuberep\ndescription: ")
    assert skill.split("---\n", 2)[2].lstrip("\n") == guide, "regenerate SKILL.md from agent_guide.md"
    agents = (ROOT / "integrations" / "AGENTS.md").read_text()
    assert guide in agents, "regenerate integrations/AGENTS.md from agent_guide.md"


def test_guide_mentions_only_real_commands() -> None:
    import re

    from kuberep.cli import app

    names = {c.name or c.callback.__name__ for c in app.registered_commands}
    names |= {g.name for g in app.registered_groups}
    for guide in (GUIDE, OPERATOR):
        used = set(re.findall(r"`kuberep ([a-z-]+)", guide.read_text()))
        assert used <= names, (guide.name, used - names)


def test_operator_guide_is_short_and_printed_with_for() -> None:
    from kuberep.cli import app

    text = OPERATOR.read_text()
    assert len(text.splitlines()) <= 30 and len(text) < len(GUIDE.read_text()) / 2
    assert "kuberep init" in text and "kuberep deploy DIR -e dev && kuberep test -e dev" in text
    res = CliRunner().invoke(app, ["agent-guide", "--for", "operator"])
    assert res.exit_code == 0 and res.output.strip() == text.strip()
    assert CliRunner().invoke(app, ["agent-guide", "--for", "nope"]).exit_code != 0
