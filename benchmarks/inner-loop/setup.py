"""Create one arm's repository for the inner-loop benchmark and print its session preamble.

    python benchmarks/inner-loop/setup.py --arm with|without --out DIR [--kuberep-bin DIR]

DIR must not exist. The repository is a fresh git repo with one commit. ``--kuberep-bin`` is the
directory holding the ``kuberep`` executable (default: the one next to this Python); the ``with`` arm
puts it on PATH, the ``without`` arm does not.
"""

from __future__ import annotations

import argparse
import shutil
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
OPERATOR = ROOT / "examples" / "operator"
COMMON = ["controller.py", "Dockerfile", ".dockerignore", "config", "samples"]
WITH_ONLY = ["kuberep-component.yaml", "test"]
# Comments in the example that name KubeREP; the 'without' arm gets neutral ones.
NEUTRAL = {
    "# Placeholder: `kuberep deploy` replaces it with the freshly built, kind-loaded image.":
        "# Build this image locally and load it into the cluster before applying.",
    '#   kubectl --kubeconfig "$(kuberep kubeconfig)" apply -f examples/operator/samples/greeting-sample.yaml':
        "#   kubectl apply -f samples/greeting-sample.yaml",
    '#   kubectl --kubeconfig "$(kuberep kubeconfig)" get greetings,configmaps':
        "#   kubectl get greetings,configmaps",
}
TOOLS = ("docker", "kind", "kubectl", "git", "python3")


def system_path() -> str:
    """The directories of the tools both arms get, then the base system directories."""
    dirs: list[str] = []
    for tool in TOOLS:
        found = shutil.which(tool)
        if not found:
            raise SystemExit(f"{tool} not found on PATH")
        if (d := str(Path(found).parent)) not in dirs:
            dirs.append(d)
    return ":".join([*dirs, "/usr/bin", "/bin"])


def neutralize(text: str) -> str:
    for old, new in NEUTRAL.items():
        text = text.replace(old, new)
    return text


def build(arm: str, out: Path) -> None:
    if out.exists():
        raise SystemExit(f"{out} exists; choose a new directory")
    out.mkdir(parents=True)
    for name in COMMON + (WITH_ONLY if arm == "with" else []):
        src = OPERATOR / name
        if src.is_dir():
            shutil.copytree(src, out / name)
        else:
            shutil.copy2(src, out / name)
    if arm == "without":
        for f in [*(out / "config").glob("*.yaml"), *(out / "samples").glob("*.yaml")]:
            f.write_text(neutralize(f.read_text()))
    (out / "README.md").write_text((HERE / "repo-README.md").read_text())
    if arm == "with":
        guide = subprocess.run([sys.executable, "-m", "kuberep.cli", "agent-guide"], capture_output=True,
                               text=True, check=True).stdout
        (out / "CLAUDE.md").write_text(guide)
    git = ["git", "-C", str(out), "-c", "user.name=bench", "-c", "user.email=bench@example.invalid"]
    subprocess.run([*git, "init", "-q"], check=True)
    subprocess.run([*git, "add", "-A"], check=True)
    subprocess.run([*git, "commit", "-q", "-m", "greeting-operator"], check=True)


def kuberep_only_dir(out: Path, kuberep_bin: Path) -> Path:
    """A directory holding only a ``kuberep`` link, so the arm gets no other tool from its venv."""
    exe = kuberep_bin / "kuberep"
    if not exe.exists():
        raise SystemExit(f"no kuberep executable in {kuberep_bin}")
    d = out.parent / ".bin-with"
    d.mkdir(parents=True, exist_ok=True)
    if not (d / "kuberep").exists():
        (d / "kuberep").symlink_to(exe)
    return d


def preamble(arm: str, out: Path, kuberep_bin: Path) -> str:
    path = f"{kuberep_only_dir(out, kuberep_bin)}:{system_path()}" if arm == "with" else system_path()
    text = (HERE / "prompts" / "preamble.md").read_text()
    return text.format(repo=out, path=path, kubeconfig=out.parent / f".kube-{arm}" / "config")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--arm", choices=["with", "without"], required=True)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--kuberep-bin", type=Path, default=Path(sys.executable).parent)
    a = ap.parse_args()
    out = a.out.resolve()
    text = preamble(a.arm, out, a.kuberep_bin.resolve())  # checks the tools before creating anything
    build(a.arm, out)
    print(text, end="")


if __name__ == "__main__":
    main()
