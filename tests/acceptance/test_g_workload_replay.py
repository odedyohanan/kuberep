"""Acceptance G - Workload replay (spec 32.G, 14 trace handling, 25 `kuberep traces`).

1. Load a small trace / trace-derived fixture.  2. Validate its schema.  3. Replay its arrival
sequence.  4. Record the effective replay inputs.  5. Repeat with same seed + config.
6. Verify input reproducibility.
"""

from __future__ import annotations

import json
from collections.abc import Iterator

import pytest

from .conftest import (
    Kuberep,
    has_command,
    needs_docker,
    requires_command,
    requires_profile,
    result_dirs,
    unique_env,
    write_fake_kubeconfig,
)

PROFILE = "scheduler-large-scale"

pytestmark = [pytest.mark.acceptance, requires_command("traces")]


@pytest.fixture
def k(tmp_path) -> Kuberep:  # type: ignore[no-untyped-def]
    (tmp_path / "w").mkdir()
    return Kuberep(home=tmp_path / "h", workdir=tmp_path / "w", kubeconfig=write_fake_kubeconfig(tmp_path / "kc"))


def _bundled_trace(k: Kuberep) -> str:
    r = k("traces", "list", "--json")
    assert r.returncode == 0, r
    traces = r.json()
    assert traces, "no traces listed"
    # prefer a bundled (offline) CPU-only trace: the replay fleet has no GPUs, and GPU jobs that can
    # never schedule correctly end the run as `incomplete`
    for preferred in ("google-2011-sample", "synthetic-small"):
        if any(t.get("name") == preferred for t in traces):
            return preferred
    for t in traces:
        blob = json.dumps(t).lower()
        if "bundled" in blob or "fixture" in blob or "local" in blob or t.get("available"):
            return t["name"]
    pytest.skip(f"no bundled trace fixture among {[t.get('name') for t in traces]}")


def test_g1_g2_list_inspect_validate(k: Kuberep) -> None:
    name = _bundled_trace(k)
    r = k("traces", "inspect", name)
    assert r.returncode == 0, r
    out = r.output.lower()
    assert "license" in out or "source" in out, "trace inspect shows no provenance/licence"


def test_g2_invalid_trace_rejected(k: Kuberep) -> None:
    if not has_command("traces", "validate"):
        pytest.skip("`kuberep traces validate` not available")
    bad = k.workdir / "bad.jsonl"
    bad.write_text('{"not": "a job"}\nnot json at all\n')
    r = k("traces", "validate", str(bad))
    assert r.returncode == 2, r
    assert "Traceback" not in r.output


@pytest.fixture(scope="module")
def env(tmp_path_factory: pytest.TempPathFactory) -> Iterator[tuple[Kuberep, str]]:
    root = tmp_path_factory.mktemp("accept-g")
    (root / "work").mkdir()
    kr = Kuberep(home=root / "home", workdir=root / "work", kubeconfig=write_fake_kubeconfig(root / "kc"))
    name = unique_env("replay")
    try:
        r = kr.up(PROFILE, name, "-t", "fleet.count=5", timeout=900)
        if r.returncode != 0:
            pytest.fail(f"up failed:\n{r}")
        yield kr, name
    finally:
        problems = kr.teardown()
        assert not problems, problems


@needs_docker
@requires_profile(PROFILE)
def test_g3_to_g6_replay_is_reproducible(env: tuple[Kuberep, str]) -> None:
    k, name = env
    trace = _bundled_trace(k)
    inputs = []
    for i in range(2):
        out = k.workdir / f"replay-{i}"
        scenario = "trace-replay"
        r = k(
            "run",
            "-e",
            name,
            "-s",
            scenario,
            "--trace",
            trace,
            "--seed",
            "5",
            "--smoke",
            "--results",
            str(out),
            timeout=1200,
        )
        assert r.returncode == 0, r
        rdir = result_dirs(out)[-1]
        wl = (rdir / "workload.jsonl").read_text()
        assert wl.strip(), "effective replay inputs not recorded"
        arrivals = [json.loads(line) for line in wl.splitlines() if line.strip()]
        keys = ("arrival", "arrival_s", "arrival_offset_s", "submit_at")
        offs = [next((a[x] for x in keys if x in a), None) for a in arrivals]
        assert all(o is not None for o in offs), "replayed jobs carry no arrival offset"
        assert offs == sorted(offs), "arrival sequence not preserved (not monotonic)"
        summ = (rdir / "summary.json").read_text()
        assert trace in summ or trace in (rdir / "effective-config.yaml").read_text(), "trace identity not recorded"
        inputs.append(wl)
    assert inputs[0] == inputs[1], "replay with same seed/config produced different inputs"
