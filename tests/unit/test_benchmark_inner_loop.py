"""The inner-loop benchmark's transcript analyzer and repository setup (benchmarks/inner-loop)."""

from __future__ import annotations

import importlib.util
import json
import shutil
import subprocess
import sys
from pathlib import Path
from types import ModuleType

import pytest

BENCH = Path(__file__).resolve().parents[2] / "benchmarks" / "inner-loop"


def _load(name: str) -> ModuleType:
    spec = importlib.util.spec_from_file_location(f"bench_{name}", BENCH / f"{name}.py")
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


analyze = _load("analyze")


def _assistant(mid: str, ts: str, tools: list[tuple[str, str, dict]], usage: dict) -> str:
    content = [{"type": "tool_use", "id": i, "name": n, "input": a} for i, n, a in tools]
    return json.dumps({"type": "assistant", "timestamp": ts, "message": {"id": mid, "content": content,
                                                                          "usage": usage}})


def _result(ts: str, tool_id: str, text: str, error: bool = False) -> str:
    return json.dumps({"type": "user", "timestamp": ts, "message": {"content": [
        {"type": "tool_result", "tool_use_id": tool_id, "content": [{"type": "text", "text": text}],
         "is_error": error}]}})


def test_category() -> None:
    assert analyze.category("Bash", {"command": "kind create cluster"}) == "env"
    assert analyze.category("Bash", {"command": "export PATH=x; cd r; kubectl get cm"}) == "env"
    assert analyze.category("Bash", {"command": "python3 -m py_compile controller.py"}) == "code"
    assert analyze.category("Bash", {"command": "grep kindness notes.txt"}) == "code"  # word boundary
    assert analyze.category("Edit", {"file_path": "config/crd.yaml"}) == "code"
    # a call that starts by reading files is code work, whatever it runs at the end
    assert analyze.category("Bash", {"command": "cd r && cat controller.py && docker ps"}) == "code"
    assert analyze.category("Bash", {"command": "python3 -m py_compile c.py && docker build ."}) == "env"
    assert analyze.category("Bash", {"command": 'K="kubectl --kubeconfig x" && $K get cm'}) == "env"


def test_shown_drops_the_session_prefix() -> None:
    assert analyze.shown("export PATH=/x:$PATH KUBECONFIG=/k; cd /r && kind create cluster\nmore") == "kind create cluster"
    assert analyze.shown("cd /r; docker build -t a . && kind load docker-image a") == \
        "docker build -t a . && kind load docker-image a"
    assert analyze.shown("export A=1") == "export A=1"
    assert analyze.shown("export A=1; cd /r\nkubectl get pods\nmore") == "kubectl get pods"


def test_analyze_counts_tokens_calls_and_shares() -> None:
    lines = [
        json.dumps({"type": "system", "subtype": "init"}),  # ignored
        _assistant("m1", "2026-12-21T10:00:00Z", [("t1", "Bash", {"command": "kind create cluster"})],
                   {"input_tokens": 10, "cache_creation_input_tokens": 1000, "cache_read_input_tokens": 0,
                    "output_tokens": 50}),
        _result("2026-12-21T10:00:30Z", "t1", "x" * 300),
        _assistant("m2", "2026-12-21T10:00:31Z", [("t2", "Edit", {"file_path": "c.py", "old": "a", "new": "b"}),
                                                  ("t3", "Bash", {"command": "kubectl apply -f x"})],
                   {"input_tokens": 5, "cache_creation_input_tokens": 400, "cache_read_input_tokens": 1000,
                    "output_tokens": 20}),
        _result("2026-12-21T10:00:32Z", "t2", "ok"),
        _result("2026-12-21T10:00:40Z", "t3", "error: boom", error=True),
        "not json",
    ]
    m = analyze.analyze(lines, "s1")
    assert m.turns == 2
    assert (m.tokens_in, m.cache_read, m.output, m.final_context) == (2415, 1000, 70, 1405)
    assert m.calls == {"env": 2, "code": 1} and m.failed == {"env": 1, "code": 0}
    assert m.env_wait_s == 39.0 and m.wall_s == 40.0
    assert m.commands == ["kind create cluster", "kubectl apply -f x"]
    assert m.chars == {"env": 378, "code": 47} and m.env_share == pytest.approx(378 / 425)
    t = analyze.total([m, m])
    assert t.calls["env"] == 4 and t.tokens_in == 4830 and t.wall_s == 80.0


@pytest.mark.skipif(shutil.which("kind") is None or shutil.which("kubectl") is None
                    or shutil.which("docker") is None, reason="kind/kubectl/docker not installed")
@pytest.mark.parametrize("arm", ["with", "without", "adopt"])
def test_setup_builds_each_arm(tmp_path: Path, arm: str) -> None:
    out = tmp_path / arm
    proc = subprocess.run([sys.executable, str(BENCH / "setup.py"), "--arm", arm, "--out", str(out)],
                          capture_output=True, text=True, check=True)
    files = {p.relative_to(out).as_posix() for p in out.rglob("*") if ".git" not in p.parts and p.is_file()}
    assert {"controller.py", "Dockerfile", "config/crd.yaml", "README.md"} <= files
    assert ("CLAUDE.md" in files) == (arm != "without")
    has_component = {"kuberep-component.yaml", "test/reconciliation.yaml"} <= files
    assert has_component == (arm == "with")
    assert not (files & {"kuberep-component.yaml", "test/reconciliation.yaml"}) or arm == "with"
    text = "".join((out / f).read_text() for f in files if f != "CLAUDE.md" and not f.startswith("test/")
                   and f != "kuberep-component.yaml")
    if arm != "with":
        assert "kuberep deploy" not in text and "kuberep kubeconfig" not in text
    assert ("bin-with" in proc.stdout) == (arm != "without")
    path = proc.stdout.split("export PATH=")[1].split(":$PATH")[0].split(":")
    assert not any((Path(d) / "kuberep").exists() for d in path if "bin-with" not in d)
    assert "KUBEREP_EXTRA_CA_FILE" not in proc.stdout and "{" not in proc.stdout
    assert f"KUBECONFIG={tmp_path}/.kube-{arm}/config" in proc.stdout
    assert "KubeREP" not in proc.stdout  # the preamble never names the tool (H2)
    log = subprocess.run(["git", "-C", str(out), "log", "--oneline"], capture_output=True, text=True, check=True)
    assert len(log.stdout.splitlines()) == 1


@pytest.mark.skipif(shutil.which("kind") is None or shutil.which("kubectl") is None
                    or shutil.which("docker") is None, reason="kind/kubectl/docker not installed")
def test_setup_ca_file_is_named_in_every_arm_alike(tmp_path: Path) -> None:
    ca = tmp_path / "ca.pem"
    ca.write_text("not a real certificate")
    texts = {}
    for arm in ("with", "without"):
        proc = subprocess.run([sys.executable, str(BENCH / "setup.py"), "--arm", arm, "--out", str(tmp_path / arm),
                               "--ca-file", str(ca)], capture_output=True, text=True, check=True)
        assert f"KUBEREP_EXTRA_CA_FILE={ca.resolve()}; cd" in proc.stdout
        assert "not a real certificate" not in proc.stdout
        texts[arm] = proc.stdout[proc.stdout.index("This network"):]
    assert texts["with"] == texts["without"]
    assert not list((tmp_path / "with").rglob("ca.pem"))


@pytest.mark.skipif(shutil.which("kind") is None or shutil.which("kubectl") is None
                    or shutil.which("docker") is None, reason="kind/kubectl/docker not installed")
def test_setup_short_operator_guide(tmp_path: Path) -> None:
    subprocess.run([sys.executable, str(BENCH / "setup.py"), "--arm", "with", "--out", str(tmp_path / "with"),
                    "--guide", "operator"], capture_output=True, text=True, check=True)
    text = (tmp_path / "with" / "CLAUDE.md").read_text()
    assert "kuberep init" in text and "scheduler-large-scale" not in text
