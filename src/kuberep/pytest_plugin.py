"""pytest plugin: a session-scoped KubeREP environment for your tests (auto-registered via ``pytest11``).

    import pytest

    @pytest.mark.kuberep(profile="operator-dev", deploy=["./my-operator"])
    def test_reconciles(kuberep_lab):
        kuberep_lab.run("controller-reconciliation").assert_success()

Profile selection (first wins): ``--kuberep-profile`` option, ``kuberep_profile`` ini value, the
first ``@pytest.mark.kuberep(profile=...)`` among the collected tests, ``operator-dev``.
``--kuberep-env NAME`` attaches to an existing persistent environment instead of creating one
(it is then never destroyed). ``--kuberep-keep`` keeps a created environment after the session.
If Docker/kind are not available the fixture **skips** the tests that use it (it never fails them).

The plugin imports nothing heavy until the fixture is requested, so having KubeREP installed does
not slow down or break unrelated test suites.
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import pytest


def pytest_addoption(parser: pytest.Parser) -> None:
    group = parser.getgroup("kuberep", "KubeREP environments")
    group.addoption("--kuberep-profile", default=None, help="profile for the kuberep_lab fixture")
    group.addoption("--kuberep-env", default=None, help="attach to this existing KubeREP environment")
    group.addoption("--kuberep-name", default=None, help="name of the environment the fixture creates")
    group.addoption("--kuberep-keep", action="store_true", default=False,
                    help="keep the environment created by kuberep_lab after the session")
    parser.addini("kuberep_profile", "default profile for the kuberep_lab fixture", default="")


def pytest_configure(config: pytest.Config) -> None:
    config.addinivalue_line(
        "markers", "kuberep(profile=None, deploy=None): KubeREP environment options for the kuberep_lab fixture")


def _marker_options(session: pytest.Session) -> dict[str, Any]:
    opts: dict[str, Any] = {"deploy": []}
    for item in getattr(session, "items", []):
        if "kuberep_lab" not in getattr(item, "fixturenames", ()):
            continue
        m = item.get_closest_marker("kuberep")
        if m is None:
            continue
        if m.kwargs.get("profile") and "profile" not in opts:
            opts["profile"] = m.kwargs["profile"]
        for p in m.kwargs.get("deploy") or []:
            if p not in opts["deploy"]:
                opts["deploy"].append(p)
    return opts


@pytest.fixture(scope="session")
def kuberep_lab(request: pytest.FixtureRequest) -> Iterator[Any]:
    """A ready :class:`kuberep.Lab` shared by the whole session (created once, destroyed at the end)."""
    from kuberep import Lab
    from kuberep.errors import PrerequisiteError

    cfg = request.config
    marks = _marker_options(request.session)
    attach = cfg.getoption("--kuberep-env")
    if attach:
        lab = Lab.attach(attach)
        created = False
    else:
        profile = cfg.getoption("--kuberep-profile") or cfg.getini("kuberep_profile") or marks.get("profile") \
            or "operator-dev"
        lab = Lab(profile, name=cfg.getoption("--kuberep-name"), persistent=True)
        try:
            lab.backend.check_prerequisites()
        except PrerequisiteError as exc:
            pytest.skip(f"KubeREP environment unavailable: {exc}")
        lab.up()
        created = lab.created  # K-CODE-16: true only if up() actually created the cluster
    try:
        for path in marks["deploy"]:
            lab.deploy(path)
        yield lab
    finally:
        if created and not cfg.getoption("--kuberep-keep"):
            lab.down()
