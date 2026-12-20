"""Real-cluster test for `verify` on a small KWOK environment (about 15 s).

Run: pytest -m integration tests/integration/test_verify.py
Needs docker and kwokctl. Set KUBEREP_IT_ENV to change the environment name (default 'it-verify').
"""

from __future__ import annotations

import os

import pytest

from kuberep.lab import Lab

pytestmark = pytest.mark.integration

ENV = os.environ.get("KUBEREP_IT_ENV", "it-verify")


def _names(result: dict, ok: bool) -> set[str]:
    return {c["name"] for c in result["checks"] if c["ok"] is ok and not c["skipped"]}


def test_verify_ready_stopped_and_restarted(tmp_path):
    lab = Lab("scheduler-large-scale", name=ENV, persistent=True, results_dir=tmp_path,
              topology={"parameters": {"fleet.count": 3}})
    lab.up()
    try:
        v = lab.verify()
        assert v["ok"], v
        assert _names(v, True) == {"state", "api", "nodes"}
        assert next(c for c in v["checks"] if c["name"] == "nodes")["detail"] == "3 Ready"

        lab.stop()
        v = Lab.attach(ENV).verify()
        assert not v["ok"]
        state = next(c for c in v["checks"] if c["name"] == "state")
        assert state["fix"] == f"kuberep start -e {ENV}"

        lab = Lab.attach(ENV)
        lab.start()
        assert lab.verify()["ok"]
    finally:
        lab.down()
