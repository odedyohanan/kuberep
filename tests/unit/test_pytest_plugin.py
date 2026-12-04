"""The kuberep pytest plugin must load silently and skip (not fail) when Docker/kind are missing."""

from __future__ import annotations

import pytest

pytest_plugins = ["pytester"]


def test_plugin_options_registered(pytester: pytest.Pytester) -> None:
    result = pytester.runpytest_inprocess("--help")
    result.stdout.fnmatch_lines(["*--kuberep-profile*", "*--kuberep-env*"])


def test_fixture_skips_without_container_runtime(pytester: pytest.Pytester, monkeypatch: pytest.MonkeyPatch,
                                                 tmp_path) -> None:  # noqa: ANN001
    monkeypatch.setenv("PATH", str(tmp_path))  # no docker / kind / kubectl
    monkeypatch.setenv("KUBEREP_HOME", str(tmp_path / "home"))
    pytester.makepyfile(
        """
        import pytest

        def test_unrelated():
            assert True

        @pytest.mark.kuberep(profile="controller-dev")
        def test_needs_cluster(kuberep_lab):
            raise AssertionError("must not run")
        """
    )
    result = pytester.runpytest_inprocess("-p", "no:cacheprovider", "-rs")
    result.assert_outcomes(passed=1, skipped=1)
    result.stdout.fnmatch_lines(["*KubeREP environment unavailable*docker*"])
