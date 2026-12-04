"""Operator development with the Python SDK (spec Acceptance B).

    python examples/python/operator_dev.py            # ephemeral: the cluster is destroyed at the end

Creates a single-node kind cluster (profile operator-dev), builds and deploys the example
greeting-operator, runs the controller-reconciliation scenario (create, modify, self-heal, invalid
spec, restart, delete) and prints measured reconciliation latencies.
"""

from __future__ import annotations

import os
from pathlib import Path

from kuberep import Lab

OPERATOR_DIR = Path(__file__).resolve().parent.parent / "operator"


def main() -> None:
    name = os.environ.get("KUBEREP_EXAMPLE_ENV", "operator-dev")
    with Lab(profile="operator-dev", name=name, results_dir="./results") as lab:
        deployed = lab.deploy(OPERATOR_DIR)
        print(f"deployed {deployed['name']} image={deployed['image']} manifests={deployed['manifests_sha256'][:12]}")

        result = lab.run(scenario="controller-reconciliation")
        print(result.summary())
        result.assert_success()  # raises ExperimentError (with the failing step) otherwise

        latency = result.value("reconcile_latency_s")
        print(f"reconcile latency p50={latency['p50']}s, controller recovery "
              f"{result.value('controller_recovery_s')['max']}s, artifacts in {result.directory}")

        # The underlying Kubernetes clients are available for anything KubeREP does not wrap:
        pods = lab.kube.core.list_namespaced_pod(deployed["namespace"]).items
        print("controller pods:", [p.metadata.name for p in pods])


if __name__ == "__main__":
    main()
