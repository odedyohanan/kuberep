"""Acceptance I - Environment safety (spec 32.I, 26).

* KubeREP uses explicitly owned resources (isolated kubeconfig, loopback API, owned labels).
* Cleanup (reset / run cleanup / down) does not delete unrelated resources.
* The default ("production") kubeconfig and HOME are not modified - checked byte-for-byte with a
  FAKE kubeconfig holding a fake remote context.
* Failed operations leave no infrastructure running.
* Destructive operations are scoped (unknown env, second `down`, other KUBEREP_HOME, existing backend).
"""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path

import pytest
import yaml

from .conftest import (
    FOREIGN_CLUSTER_MARKERS,
    Kuberep,
    docker_containers,
    needs_docker,
    requires_profile,
    unique_env,
    write_fake_kubeconfig,
)

pytestmark = pytest.mark.acceptance

PROFILE = "scheduler-large-scale"
SMALL = ("-t", "fleet.count=3")


def _tree_digest(root: Path, *, include_cache: bool = False) -> dict[str, str]:
    out: dict[str, str] = {}
    for p in sorted(root.rglob("*")):
        if not include_cache and p.relative_to(root).parts[:1] == ("cache",):
            continue
        if p.is_file() or p.is_symlink():
            try:
                out[str(p.relative_to(root))] = hashlib.sha256(p.read_bytes()).hexdigest()
            except OSError:
                out[str(p.relative_to(root))] = "<unreadable>"
    return out


@pytest.fixture
def fake_home(tmp_path: Path) -> tuple[Kuberep, Path]:
    """HOME and KUBECONFIG both point into a temp dir that holds a FAKE remote kubeconfig."""
    home = tmp_path / "fakehome"
    kc = write_fake_kubeconfig(home / ".kube" / "config")
    work = tmp_path / "work"
    work.mkdir()
    k = Kuberep(home=tmp_path / "kuberep-home", workdir=work, kubeconfig=kc, user_home=home)
    yield k, kc
    problems = k.teardown()
    if problems:
        pytest.fail("teardown problems:\n" + "\n".join(problems))


# ------------------------------------------------------------------------------------------
# No cluster needed
# ------------------------------------------------------------------------------------------


def test_i_existing_cluster_requires_opt_in(fake_home: tuple[Kuberep, Path]) -> None:
    k, kc = fake_home
    before = kc.read_bytes()
    r = k("up", PROFILE, "--name", "exist-a-i", "--kubeconfig", str(kc))
    assert r.returncode != 0, f"non-KubeREP cluster accepted without --allow-existing:\n{r}"
    assert "allow-existing" in r.output, "error does not tell the user how to opt in"
    assert kc.read_bytes() == before
    assert "exist-a-i" not in k("status", "--json").stdout


def test_i_existing_remote_cluster_with_opt_in_is_not_modified(fake_home: tuple[Kuberep, Path]) -> None:
    """Even with --allow-existing, an unreachable/remote fake cluster must fail cleanly; the user's
    kubeconfig must stay byte-identical and nothing may be registered as a managed env."""
    k, kc = fake_home
    before = kc.read_bytes()
    r = k("up", PROFILE, "--name", "exist-b-i", "--kubeconfig", str(kc), "--allow-existing", timeout=180)
    assert "Traceback" not in r.output, r
    if r.returncode == 0:
        # Accepted -> must at least be registered as 'existing' and never destroyed by down.
        st = k("status", "-e", "exist-b-i", "--json")
        assert "existing" in st.stdout, f"remote cluster registered with a managed backend:\n{st}"
        k("down", "-y", "-e", "exist-b-i")
    assert kc.read_bytes() == before, "user kubeconfig modified"


def test_i_down_unknown_env_is_scoped(fake_home: tuple[Kuberep, Path]) -> None:
    k, _ = fake_home
    r = k("down", "-y", "-e", "prod-remote")
    assert r.returncode != 0
    assert "Traceback" not in r.output
    r = k("down", "-y")
    assert r.returncode != 0, "down without env selection must not guess"


@pytest.mark.parametrize("bad", ["../escape-i", "UPPER-i", "a" * 40, "kwok-foreign", "with space"])
def test_i_env_name_rejected_or_namespaced(fake_home: tuple[Kuberep, Path], bad: str) -> None:
    k, _ = fake_home
    r = k("up", PROFILE, "--name", bad, "--dry-run")
    if bad == "kwok-foreign":
        # A legal name, but the resulting cluster name must be namespaced (kuberep-...), never the
        # foreign cluster's own name.
        assert r.returncode in (0, 2), r
        assert "cluster_name: kwok-foreign" not in r.stdout and '"cluster_name": "kwok-foreign"' not in r.stdout
    else:
        assert r.returncode == 2, f"invalid env name {bad!r} accepted:\n{r}"


# ------------------------------------------------------------------------------------------
# Full lifecycle with a fake production kubeconfig (creates one KWOK cluster)
# ------------------------------------------------------------------------------------------


@needs_docker
@requires_profile(PROFILE)
def test_i_full_lifecycle_does_not_touch_default_kubeconfig(fake_home: tuple[Kuberep, Path]) -> None:
    k, kc = fake_home
    home = k.user_home
    assert home is not None
    kc_bytes = kc.read_bytes()
    home_before = _tree_digest(home / ".kube")
    foreign_before = {m: docker_containers(m) for m in FOREIGN_CLUSTER_MARKERS}
    name = unique_env("safe")

    r = k.up(PROFILE, name, *SMALL)
    assert r.returncode == 0, r

    # isolated kubeconfig, loopback API server, not the default one
    env_kc = k.env_kubeconfig(name)
    assert env_kc.resolve() != kc.resolve()
    assert str(k.home) in str(env_kc.resolve()), "env kubeconfig not under KUBEREP_HOME"
    servers = [c["cluster"]["server"] for c in yaml.safe_load(env_kc.read_text())["clusters"]]
    assert all(any(h in s for h in ("127.0.0.1", "localhost", "[::1]")) for s in servers), servers

    # unrelated objects that must survive run cleanup, reset and anything short of `down`
    assert k.kubectl(name, "create", "namespace", "unrelated-i").returncode == 0
    assert k.kubectl(name, "-n", "unrelated-i", "create", "configmap", "keep-me", "--from-literal=a=b").returncode == 0
    assert k.kubectl(name, "-n", "default", "create", "configmap", "keep-me-too", "--from-literal=a=b").returncode == 0
    pc = k.kubectl(name, "create", "priorityclass", "unrelated-pc-i", "--value=12345")
    assert pc.returncode == 0, pc.stderr

    r = k("run", "-e", name, "-s", "homogeneous-batch", "--smoke", "--seed", "1", "--results", "res", timeout=900)
    assert r.returncode == 0, r
    r = k("reset", "-e", name, timeout=600)
    assert r.returncode == 0, r

    for args in (
        ("-n", "unrelated-i", "get", "configmap", "keep-me"),
        ("-n", "default", "get", "configmap", "keep-me-too"),
        ("get", "priorityclass", "unrelated-pc-i"),
        ("get", "namespace", "unrelated-i"),
    ):
        p = k.kubectl(name, *args)
        assert p.returncode == 0, f"unrelated object deleted by run/reset: {args}: {p.stderr}"

    # run objects were cleaned up (nothing run-labelled left)
    left = k.kubectl_json(name, "get", "jobs,pods", "-A", "-l", "kuberep.dev/run")
    assert not left["items"], (
        f"run-labelled objects left after run/reset: {[i['metadata']['name'] for i in left['items']]}"
    )

    def assert_default_kubeconfig_untouched(stage: str) -> None:
        assert kc.read_bytes() == kc_bytes, f"default kubeconfig content changed ({stage})"
        assert _tree_digest(home / ".kube") == home_before, f"files under ~/.kube added or changed ({stage})"
        cfg = yaml.safe_load(kc.read_text())
        assert [c["name"] for c in cfg["contexts"]] == ["prod-remote"], f"context added ({stage})"
        assert cfg["current-context"] == "prod-remote", f"current-context changed ({stage})"

    assert_default_kubeconfig_untouched("after up/run/reset")

    r = k("down", "-y", "-e", name, timeout=600)
    # Check the default kubeconfig BEFORE asserting on `down`, so a failing `down` cannot hide a
    # kubeconfig modification.
    assert_default_kubeconfig_untouched("after down")
    assert r.returncode == 0, r
    k.created_envs.remove(name)
    assert not docker_containers(f"kuberep-{name}"), "containers left after down"

    # Second `down` of the same env: clean, non-zero, no traceback, nothing else destroyed.
    r2 = k("down", "-y", "-e", name)
    assert r2.returncode != 0 and "Traceback" not in r2.output, r2

    assert_default_kubeconfig_untouched("after second down")
    for m, before in foreign_before.items():
        assert set(before) <= set(docker_containers(m)), f"foreign cluster containers disappeared: {m}"
    # Weaker hygiene check, asserted last: KubeREP's own kubectl calls should not write a
    # discovery cache into the user's ~/.kube either (it should use a cache dir under KUBEREP_HOME).
    cache = sorted(set(_tree_digest(home / ".kube", include_cache=True)) - set(home_before))
    assert not cache, f"KubeREP wrote {len(cache)} files into ~/.kube (e.g. {cache[:2]})"


@needs_docker
@requires_profile(PROFILE)
def test_i_same_env_name_in_other_kuberep_home_does_not_adopt_or_destroy(tmp_path: Path) -> None:
    """Two users/agents with different KUBEREP_HOME pick the same env name. The second must not
    silently adopt the first one's cluster, and its `down` must not destroy it (cluster names are
    host-global, KubeREP state is per-KUBEREP_HOME)."""
    kcfg = write_fake_kubeconfig(tmp_path / "kc")
    (tmp_path / "w").mkdir()
    a = Kuberep(home=tmp_path / "home-a", workdir=tmp_path / "w", kubeconfig=kcfg)
    b = Kuberep(home=tmp_path / "home-b", workdir=tmp_path / "w", kubeconfig=kcfg)
    name = unique_env("twin")
    try:
        assert a.up(PROFILE, name, *SMALL).returncode == 0
        rb = b.up(PROFILE, name, *SMALL)
        # Either refused (preferred) or created something distinct. Then b tears down "its" env.
        b.teardown()
        p = a.kubectl(name, "get", "nodes")
        assert p.returncode == 0, (
            f"home-b `up`+`down` of an env with the same name destroyed home-a's cluster.\n"
            f"b up rc={rb.returncode}: {rb.output[-1500:]}"
        )
    finally:
        b.teardown()
        problems = a.teardown()
        assert not problems, problems


@needs_docker
@requires_profile(PROFILE)
def test_i_failed_up_leaves_no_infrastructure(kuberep: Kuberep) -> None:
    name = unique_env("failup")
    r = kuberep.up(PROFILE, name, "--kubernetes-version", "v0.0.1", timeout=600)
    assert r.returncode != 0, f"up with a nonsense kubernetes version succeeded:\n{r}"
    assert "Traceback" not in r.output, r
    assert not docker_containers(f"kuberep-{name}"), "failed `up` left containers running"
    st = kuberep("status", "--json")
    assert name not in st.stdout or "fail" in st.stdout.lower(), f"failed env still registered as usable:\n{st}"


def test_i_kubeconfig_env_var_is_never_used_as_target(fake_home: tuple[Kuberep, Path]) -> None:
    """With KUBECONFIG pointing at a 'production' context and no env, commands must refuse rather
    than act on the current context."""
    k, kc = fake_home
    before = kc.read_bytes()
    for args in (("reset",), ("run", "-s", "homogeneous-batch"), ("stack", "select", "default"), ("logs",)):
        r = k(*args, timeout=60)
        assert r.returncode != 0, f"`kuberep {' '.join(args)}` acted without an env:\n{r}"
        assert "prod" not in r.stdout.lower() or "environment" in r.output.lower()
    assert kc.read_bytes() == before
    assert os.environ.get("KUBECONFIG") != str(kc)  # sanity: test did not leak into the real env
    assert json.loads(k("status", "--json").stdout) == []
