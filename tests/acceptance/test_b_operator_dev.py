"""Acceptance B - Operator development (spec 32.B, 16 profile operator-dev, 24 `lab.deploy`).

1. Start a real local Kubernetes environment.  2. Deploy an example operator/controller.
3. Create a resource requiring reconciliation.  4. Observe the actual reconciliation outcome.
5. Modify the resource.  6. Observe convergence.  7. Collect diagnostics.  8. Clean up.

The example operator is discovered from the repository (``examples/``) - the spec requires the
project to ship one (section 37). Gated on the ``operator-dev`` profile and ``kuberep deploy``.
"""

from __future__ import annotations

import json
import time
from collections.abc import Iterator
from pathlib import Path

import pytest
import yaml

from .conftest import (
    REPO_ROOT,
    Kuberep,
    needs_docker,
    requires_command,
    requires_profile,
    unique_env,
    write_fake_kubeconfig,
)

PROFILE = "operator-dev"

pytestmark = [pytest.mark.acceptance, needs_docker, requires_profile(PROFILE), requires_command("deploy")]


def _example_operator() -> tuple[Path, Path, dict]:
    """Find a shipped example operator: a dir under examples/ with a CRD and a sample CR."""
    for d in sorted((REPO_ROOT / "examples").glob("**/")) if (REPO_ROOT / "examples").is_dir() else []:
        if not (d / "kuberep-component.yaml").exists():  # a deployable component directory
            continue
        crds, samples = [], []
        for f in d.glob("**/*.yaml"):
            for doc in yaml.safe_load_all(f.read_text()):
                if not isinstance(doc, dict):
                    continue
                if doc.get("kind") == "CustomResourceDefinition":
                    crds.append(doc)
                elif doc.get("apiVersion", "").count("/") == 1 and "sample" in f.name.lower():
                    samples.append((f, doc))
        if crds and samples:
            return d, samples[0][0], samples[0][1]
    pytest.skip("no example operator (examples/** with a CRD and a *sample*.yaml CR) shipped yet")


@pytest.fixture(scope="module")
def env(tmp_path_factory: pytest.TempPathFactory) -> Iterator[tuple[Kuberep, str]]:
    root = tmp_path_factory.mktemp("accept-b")
    (root / "work").mkdir()
    k = Kuberep(home=root / "home", workdir=root / "work", kubeconfig=write_fake_kubeconfig(root / "kc"))
    name = unique_env("opdev")
    try:
        r = k.up(PROFILE, name, timeout=900)
        if r.returncode != 0:
            pytest.fail(f"B.1 up failed:\n{r}")
        yield k, name
    finally:
        problems = k.teardown()
        assert not problems, problems


def _wait(pred, timeout: float = 180, interval: float = 2.0):  # type: ignore[no-untyped-def]
    deadline = time.time() + timeout
    last = None
    while time.time() < deadline:
        last = pred()
        if last:
            return last
        time.sleep(interval)
    return last


def test_b_operator_lifecycle(env: tuple[Kuberep, str]) -> None:
    k, name = env
    # B.1 real nodes (not KWOK)
    nodes = k.kubectl_json(name, "get", "nodes")["items"]
    assert nodes and all(n["metadata"].get("annotations", {}).get("kwok.x-k8s.io/node") != "fake" for n in nodes)

    op_dir, sample_file, sample = _example_operator()
    # B.2 deploy
    r = k("deploy", str(op_dir), "-e", name, timeout=900)
    assert r.returncode == 0, r
    # B.3 create CR
    ns = sample.get("metadata", {}).get("namespace", "default")
    p = k.kubectl(name, "apply", "-f", str(sample_file))
    assert p.returncode == 0, p.stderr
    kind = sample["kind"].lower()
    cr = sample["metadata"]["name"]

    # B.4 actual reconciliation outcome: the CR gets a status and/or owned children
    def reconciled() -> dict | None:
        q = k.kubectl(name, "-n", ns, "get", kind, cr, "-o", "json")
        if q.returncode != 0:
            return None
        obj = json.loads(q.stdout)
        return obj if obj.get("status") else None

    obj = _wait(reconciled)
    assert obj, "custom resource never reconciled (no .status written)"

    # B.5/B.6 modify desired state and observe convergence (observedGeneration catches up)
    gen_before = obj["metadata"]["generation"]
    spec = obj.get("spec", {})
    int_field = next((key for key, v in spec.items() if isinstance(v, int) and not isinstance(v, bool)), None)
    str_field = next((key for key, v in spec.items() if isinstance(v, str)), None)
    if int_field is not None:
        field, new_value = int_field, spec[int_field] + 1
    elif str_field is not None:
        field, new_value = str_field, spec[str_field] + "x"
    else:
        pytest.skip("sample CR has no integer or string spec field to modify")
    patch = json.dumps({"spec": {field: new_value}})
    p = k.kubectl(name, "-n", ns, "patch", kind, cr, "--type", "merge", "-p", patch)
    assert p.returncode == 0, p.stderr

    def converged() -> dict | None:
        o = reconciled()
        if not o or o["metadata"]["generation"] <= gen_before:
            return None
        st = o.get("status", {})
        if "observedGeneration" in st:
            return o if st["observedGeneration"] >= o["metadata"]["generation"] else None
        return o if json.dumps(st).count(str(new_value)) else None

    assert _wait(converged), "resource did not converge after modification"

    # `kuberep test` (spec 25) should run the operator's assertions and pass
    t = k("test", "-e", name, timeout=900)
    assert t.returncode == 0, t

    # B.7 diagnostics
    out = k.workdir / "diag"
    r = k("diagnostics", "-e", name, "-o", str(out), timeout=300)
    assert r.returncode == 0, r
    files = [p.name for p in out.rglob("*") if p.is_file()]
    assert files, "diagnostics produced no files"
    assert any("log" in f for f in files) or (out / "logs").exists(), f"no controller logs in diagnostics: {files}"

    # logs command shows controller output
    lg = k("logs", "-e", name, "-n", ns)
    assert lg.returncode == 0, lg


def test_b_deploy_without_env_fails(tmp_path: Path) -> None:
    (tmp_path / "w").mkdir()
    k = Kuberep(home=tmp_path / "h", workdir=tmp_path / "w", kubeconfig=write_fake_kubeconfig(tmp_path / "kc"))
    r = k("deploy", str(tmp_path))
    assert r.returncode != 0 and "Traceback" not in r.output, r
