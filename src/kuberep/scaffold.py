"""Write a starting ``kuberep-component.yaml`` from a directory's manifests (`kuberep init DIR`).

Agents adopting KubeREP in a project that has none wrote the file by hand and got ``crds:`` wrong
(a file path instead of a CRD name), then waited out the deploy timeout. This derives the file from
what the manifests already say:

* manifests: with a ``kustomization.yaml`` under the usual directories (config/, deploy/,
  manifests/, k8s/, kubernetes/), ``{kustomize: <dir>}``, preferring ``config/default/`` (the
  kubebuilder layout); otherwise every YAML file there, else the YAML files in DIR itself. Files
  under ``samples/``, kustomize patch files and kustomization files are left out, and so are files
  holding only Namespace objects (KubeREP creates the namespace);
* namespace: the kustomization's ``namespace:``, else the one Namespace object the manifests ship,
  else the manifests' own ``metadata.namespace`` if they agree, else the namespace RBAC bindings
  give the manifests' ServiceAccounts, else ``<name>-system``;
* image: with a Dockerfile in DIR, the repository of the first container of the first full
  Deployment (one with a selector, not a patch), after a kustomize ``images:`` rename;
* readiness and controller: the full Deployments, each once (with the kustomization's
  ``namePrefix``).

CRDs in the manifests are waited for automatically, so ``crds`` stays empty. The result is parsed,
and rendered too unless it uses kustomize (rendering that needs ``kubectl``), before it is written.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml

from .deploy import MANIFEST_FILE, NAME_RE, DevComponent, _containers, _image_repo, render
from .errors import ConfigError

MANIFEST_DIRS = ("config", "deploy", "manifests", "k8s", "kubernetes")
NAMESPACED_SKIP = {"Namespace", "CustomResourceDefinition", "ClusterRole", "ClusterRoleBinding"}
KUSTOMIZATION = ("kustomization.yaml", "kustomization.yml", "Kustomization")


def _load(path: Path) -> list[dict[str, Any]]:
    try:
        docs = [d for d in yaml.safe_load_all(path.read_text()) if isinstance(d, dict)]
    except yaml.YAMLError:
        return []
    return [d for d in docs if d.get("apiVersion") and d.get("kind") and (d.get("metadata") or {}).get("name")]


def _skipped(rel: Path) -> bool:
    """Not a manifest to apply: samples (custom resources), kustomize patches and kustomizations."""
    return ("samples" in rel.parts[:-1] or "patch" in rel.name.lower() or rel.name in KUSTOMIZATION
            or rel.name == MANIFEST_FILE)


def _dirs(root: Path) -> list[Path]:
    return [root / d for d in MANIFEST_DIRS if (root / d).is_dir()]


def _manifest_files(root: Path) -> list[tuple[str, list[dict[str, Any]]]]:
    dirs = _dirs(root)
    candidates = (sorted(f for d in dirs for f in d.rglob("*") if f.suffix in (".yaml", ".yml")) if dirs
                  else sorted(f for f in root.iterdir() if f.suffix in (".yaml", ".yml")))
    found = []
    for f in candidates:
        rel = f.relative_to(root)
        if _skipped(rel):
            continue
        docs = _load(f)
        if docs and not all(d["kind"] == "Namespace" for d in docs):
            found.append((rel.as_posix(), docs))
    return found


def _kustomization(root: Path) -> Path | None:
    """The kustomization to deploy: config/default/ first, else the shallowest one."""
    found = sorted((f for d in _dirs(root) for f in d.rglob("*") if f.name in KUSTOMIZATION),
                   key=lambda f: (f.parent != root / "config" / "default", len(f.parts), str(f)))
    return found[0] if found else None


def _kustomize_images(root: Path) -> dict[str, str]:
    """``images:`` renames from every kustomization (name -> newName)."""
    out: dict[str, str] = {}
    for f in (f for d in _dirs(root) for f in d.rglob("*") if f.name in KUSTOMIZATION):
        try:
            data = yaml.safe_load(f.read_text()) or {}
        except yaml.YAMLError:
            continue
        for img in data.get("images") or [] if isinstance(data, dict) else []:
            if isinstance(img, dict) and img.get("name") and img.get("newName"):
                out[str(img["name"])] = str(img["newName"])
    return out


def _sanitize(name: str) -> str:
    out = "".join(c if c.isalnum() else "-" for c in name.lower()).strip("-")
    return out[:63].strip("-") or "component"


def _namespace(docs: list[dict[str, Any]], fallback: str) -> str:
    shipped = {d["metadata"]["name"] for d in docs if d["kind"] == "Namespace"}
    if len(shipped) == 1:
        return str(shipped.pop())
    own = {d["metadata"].get("namespace") for d in docs if d["kind"] not in NAMESPACED_SKIP}
    own.discard(None)
    if len(own) == 1:
        return str(own.pop())
    accounts = {d["metadata"]["name"] for d in docs if d["kind"] == "ServiceAccount"}
    bound = {s.get("namespace") for d in docs if d["kind"] in ("RoleBinding", "ClusterRoleBinding")
             for s in d.get("subjects") or [] if s.get("kind") == "ServiceAccount" and s.get("name") in accounts}
    bound.discard(None)
    return str(bound.pop()) if len(bound) == 1 else f"{fallback}-system"


def _full(d: dict[str, Any]) -> bool:
    """A whole Deployment, not a kustomize patch: it has a selector and an image."""
    return bool((d.get("spec") or {}).get("selector")) and any(c.get("image") for c in _containers(d))


def scaffold(root: Path, name: str | None = None) -> str:
    """The text of a ``kuberep-component.yaml`` for ``root`` (validated, not written)."""
    if not root.is_dir():
        raise ConfigError(f"'{root}' is {'not a directory' if root.exists() else 'missing'}",
                          hint="pass the component directory: the one with the Dockerfile and config/ (or deploy/)")
    root = root.resolve()
    files = _manifest_files(root)
    kust = _kustomization(root)
    if not files:
        raise ConfigError(f"no Kubernetes manifests found in {root.name}/ "
                          f"(looked in {', '.join(d + '/' for d in MANIFEST_DIRS)} and the directory itself)",
                          hint=f"write {MANIFEST_FILE} by hand: see `kuberep schema DevComponent`")
    docs = [d for _, ds in files for d in ds]
    full: dict[str, dict[str, Any]] = {}
    for d in docs:  # each Deployment once, in file order
        if d["kind"] == "Deployment" and _full(d):
            full.setdefault(d["metadata"]["name"], d)
    deployments = list(full.values())
    name = _sanitize(name or (deployments[0]["metadata"]["name"] if deployments else root.name))
    if not NAME_RE.match(name):
        raise ConfigError(f"cannot derive a valid component name from '{name}'", hint="pass --name")
    kdata: dict[str, Any] = {}
    if kust:
        loaded = yaml.safe_load(kust.read_text())
        kdata = loaded if isinstance(loaded, dict) else {}
    kust_ns, prefix = kdata.get("namespace"), str(kdata.get("namePrefix") or "")
    spec: dict[str, Any] = {"namespace": str(kust_ns) if kust_ns else _namespace(docs, name)}
    images = [c["image"] for d in deployments for c in _containers(d) if c.get("image")]
    if (root / "Dockerfile").is_file() and images:
        repo = _image_repo(images[0])
        repo = _kustomize_images(root).get(repo, repo) if kust else repo
        spec["image"] = {"repository": repo, "context": ".", "dockerfile": "Dockerfile"}
    spec["manifests"] = ({"kustomize": kust.parent.relative_to(root).as_posix()} if kust
                         else {"paths": [f for f, _ in files]})
    if deployments:
        names = [prefix + d["metadata"]["name"] for d in deployments]  # as kustomize names them
        spec["readiness"] = {"deployments": names, "timeout": 180}
        spec["controller"] = {"deployment": names[0]}
    data = {"apiVersion": "kuberep.dev/v1alpha1", "kind": "DevComponent",
            "metadata": {"name": name, "description": f"{name} (generated by `kuberep init`; review and edit)"},
            "spec": spec}
    comp = DevComponent.model_validate(data)
    header = ("# Generated by `kuberep init`. Schema: `kuberep schema DevComponent`.\n"
              "# CRDs in the manifests are applied and waited for automatically (no `crds:` needed).\n"
              "# Add controller.reconcile_log_pattern and test.definition to use `kuberep test`.\n")
    if kust:
        header += "# Uses kustomize: check the Deployment names with `kuberep deploy --dry-run`.\n"
    else:
        render(comp, root, image_ref=f"{spec['image']['repository']}:check" if "image" in spec else None)
    return header + yaml.safe_dump(data, sort_keys=False)
