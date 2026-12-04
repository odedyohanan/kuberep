"""Acceptance J - User experience (spec 32.J, 36 README).

Scripted walk-through of the README quick start: the README's own shell commands are extracted
and executed (with an isolated KUBEREP_HOME, env name suffixed -i). The README must document:
install, start a profile, run an experiment, inspect results, reset, shut down. Also checks that
documentation claims are backed by the product (spec 41 'documentation describing features that
do not exist').
"""

from __future__ import annotations

import re
import shlex

import pytest

from .conftest import REPO_ROOT, Kuberep, has_command, needs_docker, result_dirs

pytestmark = pytest.mark.acceptance

README = REPO_ROOT / "README.md"


def _readme() -> str:
    return README.read_text() if README.is_file() else ""


def _shell_blocks(text: str) -> list[str]:
    return re.findall(r"```(?:bash|sh|shell|console)\n(.*?)```", text, flags=re.S)


def _kuberep_commands(text: str) -> list[list[str]]:
    cmds = []
    for block in _shell_blocks(text):
        for raw in block.replace("\\\n", " ").splitlines():
            line = raw.strip().lstrip("$ ").strip()
            if line.startswith("kuberep "):
                cmds.append(shlex.split(line.split(" #")[0]))
    return cmds


def test_j_readme_exists_and_covers_quick_start() -> None:
    text = _readme()
    if not text.strip():
        pytest.fail("README.md is empty - spec 36 requires install, quick start, profiles, troubleshooting")
    low = text.lower()
    for topic in ("install", "kuberep up", "kuberep run", "kuberep reset", "kuberep down", "results"):
        assert topic in low, f"README does not cover '{topic}'"


def test_j_readme_commands_exist_in_cli() -> None:
    """Every `kuberep X` command shown in the README must exist in `kuberep --help`."""
    cmds = _kuberep_commands(_readme())
    if not cmds:
        pytest.skip("README has no kuberep commands yet")
    missing = sorted({c[1] for c in cmds if len(c) > 1 and not c[1].startswith("-") and not has_command(c[1])})
    assert not missing, f"README documents commands that do not exist: {missing}"


def test_j_readme_profiles_exist() -> None:
    from .conftest import catalog_names

    cmds = _kuberep_commands(_readme())
    ups = [c[2] for c in cmds if len(c) > 2 and c[1] == "up" and not c[2].startswith("-")]
    missing = [p for p in ups if p not in catalog_names("profiles")]
    assert not missing, f"README starts profiles that are not in the catalog: {missing}"


def test_j_python_deploy_backing_module_exists(kuberep: Kuberep) -> None:
    """`help(kuberep.Lab.deploy)` says 'see kuberep.deploy' - the documented module must exist."""
    r = kuberep.python("import kuberep, inspect; print(inspect.getdoc(kuberep.Lab.deploy))")
    assert r.returncode == 0, r
    if "kuberep.deploy" in r.stdout:
        r2 = kuberep.python("import kuberep.deploy")
        assert r2.returncode == 0, f"Lab.deploy refers to kuberep.deploy which does not exist:\n{r2}"


@needs_docker
def test_j_readme_walkthrough(kuberep: Kuberep) -> None:
    """Execute the README quick start verbatim (kuberep commands only), adding `--name <x>-i`
    to `up` and `-e <x>-i` to env-scoped commands so it runs isolated."""
    cmds = _kuberep_commands(_readme())
    if not any(len(c) > 1 and c[1] == "up" for c in cmds):
        pytest.skip("README has no quick start with `kuberep up` yet")
    env_name = "readme-i"
    env_scoped = {
        "run",
        "status",
        "reset",
        "down",
        "stack",
        "logs",
        "diagnostics",
        "kubeconfig",
        "stop",
        "start",
        "deploy",
        "test",
    }
    friction: list[str] = []
    for c in cmds:
        # the README runs from the repository root (`cd kuberep`); this harness runs in a temp workdir
        args = [str(REPO_ROOT / a.removeprefix("./")) if a.removeprefix("./").startswith("examples/") else a
                for a in c[1:]]
        if not args or args[0] in {"compare"}:  # compare --profile would create a 2nd cluster
            continue
        if args[0] == "up":
            kuberep.created_envs.append(env_name)
            args = [*args, "--name", env_name]
        elif args[0] in env_scoped and "-e" not in args and "--env" not in args:
            args = (
                [*args[:2], "-e", env_name, *args[2:]] if args[0] == "stack" else [args[0], "-e", env_name, *args[1:]]
            )
        if args[0] == "down" and "-y" not in args:
            args.append("-y")
        r = kuberep(*args, timeout=1800)
        if r.returncode != 0:
            friction.append(f"README step failed: kuberep {' '.join(args)} -> rc={r.returncode}\n{r.output[-1500:]}")
            break
        if args[0] == "down":
            kuberep.created_envs.remove(env_name)
    assert not friction, "\n".join(friction)
    assert result_dirs(kuberep.workdir / "results") or any(kuberep.workdir.rglob("summary.json")), (
        "README walk-through produced no results to inspect"
    )
