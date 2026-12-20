"""Real-cluster test for the `observability` external component on a small KWOK environment (about 1 min).

Run: pytest -m integration tests/integration/test_observability.py
Needs docker (with compose), kwokctl, and the pinned Prometheus and Grafana images (pulled on first use).
KUBEREP_IT_ENV changes the environment name (default 'it-observability').
"""

from __future__ import annotations

import json
import os

import pytest

from kuberep import tools
from kuberep.components.external import http_get
from kuberep.lab import Lab

pytestmark = pytest.mark.integration

ENV = os.environ.get("KUBEREP_IT_ENV", "it-observability")
PROJECT = f"kuberep-{ENV}-observability"


def _project_containers() -> list[str]:
    out = tools.run(["docker", "ps", "-a", "--filter", f"label=com.docker.compose.project={PROJECT}",
                     "--format", "{{.Names}}"], timeout=30).stdout
    return out.split()


def test_observability_scrapes_the_cluster_and_goes_with_it(tmp_path):
    lab = Lab("scheduler-large-scale", name=ENV, persistent=True, results_dir=tmp_path,
              topology={"parameters": {"fleet.count": 3}})
    lab.up()
    try:
        rep = lab.install_component("observability")
        assert "targets up" in rep.functional, rep.functional
        ep = lab.status()["endpoints"]["observability"]
        assert ep["prometheus"].startswith("http://127.0.0.1:") and ep["grafana"].startswith("http://127.0.0.1:")

        status, body = http_get(ep["prometheus"] + "/api/v1/query?query=up")
        assert status == 200
        up = {r["metric"]["job"]: r["value"][1] for r in json.loads(body)["data"]["result"]}
        assert up.get("kube-apiserver") == "1", up
        assert up.get("kube-scheduler") == "1", up

        v = lab.verify()
        assert v["ok"], v
        assert len(_project_containers()) == 2

        lab.stop()
        assert all("Exited" in s for s in tools.run(
            ["docker", "ps", "-a", "--filter", f"label=com.docker.compose.project={PROJECT}",
             "--format", "{{.Status}}"], timeout=30).stdout.splitlines())
        lab = Lab.attach(ENV)
        lab.start()
        assert lab.verify()["ok"]
    finally:
        lab.down()
    assert _project_containers() == []
