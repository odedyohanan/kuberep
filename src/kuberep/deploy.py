"""Deploy a component under development (operator / controller) into a KubeREP environment.

A component directory is described by ``kuberep-component.yaml`` (kind ``DevComponent``)::

    apiVersion: kuberep.dev/v1alpha1
    kind: DevComponent
    metadata: {name: greeting-operator}
    spec:
      namespace: greeting-system
      image: {repository: kuberep.local/greeting-operator, context: ., dockerfile: Dockerfile}
      manifests: {paths: [config/]}          # or {kustomize: config/}
      crds: [greetings.demo.kuberep.dev]
      readiness: {deployments: [greeting-operator], timeout: 180}
      controller: {deployment: greeting-operator}
      test: {scenarios: [controller-reconciliation], definition: test/reconciliation.yaml}

``deploy()`` steps: docker build -> tag by image ID -> ``kind load docker-image`` (backend
capability ``image-loading``) -> render manifests (image substituted, ownership labels added) into
``<env dir>/deployments/<name>/`` -> apply CRDs, wait Established -> apply the rest -> wait for
deployments to be available -> return a record (image ID, manifest checksum, timings) that the Lab
keeps in the environment state and copies into every later result's artifacts.

KubeREP does not push to a registry: ``kind load`` puts the image straight into the node's
containerd, which is all a local single-cluster workflow needs (see docs/profiles/operator-dev.md).
"""

from __future__ import annotations

import functools
import hashlib
import json
import logging
import os
import re
import shutil
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

import yaml
from pydantic import Field, ValidationError, model_validator

from . import tools
from .config import KINDS, Capability, Metadata, Strict, format_validation_error
from .errors import CapabilityError, ComponentError, ConfigError, KubeREPError, SafetyError
from .safety import OWNED_LABEL_KEY, OWNED_LABEL_VALUE

if TYPE_CHECKING:
    from .lab import Lab

log = logging.getLogger("kuberep.deploy")

MANIFEST_FILE = "kuberep-component.yaml"
from .safety import COMPONENT_LABEL  # noqa: E402,F401

POD_TEMPLATE_KINDS = {"Deployment", "StatefulSet", "DaemonSet", "ReplicaSet", "Job"}
NAME_RE = re.compile(r"^[a-z0-9]([-a-z0-9]{0,61}[a-z0-9])?$")


# --------------------------------------------------------------------------- schema


class ImageSpec(Strict):
    repository: str = Field(description="image name used in the manifests; every container whose image has this "
                                        "repository (any tag) is switched to the built image")
    build: bool = True
    context: str = "."
    dockerfile: str = "Dockerfile"
    build_args: dict[str, str] = Field(default_factory=dict)
    tag: str | None = Field(None, description="fixed tag; default: 'sha-<first 12 hex of the image ID>'")

    @model_validator(mode="after")
    def _repo(self) -> ImageSpec:
        if ":" in self.repository.rsplit("/", 1)[-1] or "@" in self.repository:
            raise ValueError("image.repository must not contain a tag or digest")
        return self


class ManifestSpec(Strict):
    paths: list[str] = Field(default_factory=list, description="YAML files or directories (*.yaml, *.yml; sorted)")
    kustomize: str | None = Field(None, description="directory rendered with `kubectl kustomize`")

    @model_validator(mode="after")
    def _one(self) -> ManifestSpec:
        if bool(self.paths) == bool(self.kustomize):
            raise ValueError("set exactly one of manifests.paths or manifests.kustomize")
        return self


class DevReadiness(Strict):
    deployments: list[str] = Field(default_factory=list)
    timeout: int = 180


class ControllerSpec(Strict):
    deployment: str | None = Field(None, description="controller Deployment (restart steps, log collection)")
    reconcile_log_pattern: str | None = Field(
        None, description="regex matching one log line per successful reconcile; optional named group "
                          "'duration_ms' feeds the controller-side reconcile duration metric")
    error_log_pattern: str | None = Field(None, description="regex matching one log line per failed reconcile")

    @model_validator(mode="after")
    def _regex(self) -> ControllerSpec:
        for p in (self.reconcile_log_pattern, self.error_log_pattern):
            if p:
                try:
                    re.compile(p)
                except re.error as exc:
                    raise ValueError(f"invalid regex {p!r}: {exc}") from exc
        return self


class TestSpec(Strict):
    scenarios: list[str] = Field(default_factory=list, description="scenarios `kuberep test` runs")
    definition: str | None = Field(None, description="ReconciliationTest file (relative to the component dir)")


CRD_GRACE_SECONDS = 30  # how long a spec.crds name absent at apply time may take to appear (see deploy())
CRD_NAME_RE = re.compile(r"^[a-z0-9]([-a-z0-9]*[a-z0-9])?(\.[a-z0-9]([-a-z0-9]*[a-z0-9])?)+$")


class DevComponentSpec(Strict):
    namespace: str
    image: ImageSpec | None = None
    manifests: ManifestSpec
    crds: list[str] = Field(default_factory=list, description=(
        "extra CRD names (<plural>.<group>) to wait for. CRDs in the manifests are found and waited for "
        "automatically; list here only CRDs installed by something else. Manifest files go under "
        "manifests.paths"))
    readiness: DevReadiness = Field(default_factory=DevReadiness)
    controller: ControllerSpec = Field(default_factory=ControllerSpec)
    test: TestSpec = Field(default_factory=TestSpec)

    @model_validator(mode="after")
    def _crd_names(self) -> DevComponentSpec:
        for name in self.crds:
            if "/" in name or name.endswith((".yaml", ".yml", ".json")) or not CRD_NAME_RE.match(name):
                raise ValueError(
                    f"crds: '{name}' is not a CRD name. crds lists CRD names such as greetings.demo.example.com "
                    f"(<plural>.<group>); put manifest files, CRD files included, under manifests.paths")
        return self


class DevComponent(Strict):
    apiVersion: Literal["kuberep.dev/v1alpha1"] = "kuberep.dev/v1alpha1"
    kind: Literal["DevComponent"] = "DevComponent"
    metadata: Metadata
    spec: DevComponentSpec

    @model_validator(mode="after")
    def _names(self) -> DevComponent:
        for what, v in (("metadata.name", self.metadata.name), ("spec.namespace", self.spec.namespace)):
            if not NAME_RE.match(v):
                raise ValueError(f"{what} '{v}' must be a DNS label (lowercase letters, digits, '-')")
        return self


KINDS.setdefault("DevComponent", DevComponent)


# --------------------------------------------------------------------------- loading / rendering


def resolve_manifest_path(path: str | Path) -> Path:
    p = Path(path).expanduser()
    if p.is_dir():
        p = p / MANIFEST_FILE
    if not p.is_file():
        raise ConfigError(f"no {MANIFEST_FILE} found at '{path}'",
                          hint=f"create one with `kuberep init {path}` (derived from the manifests), or write it "
                               "by hand: `kuberep schema DevComponent`, examples/operator/")
    return p.resolve()


def load_component(path: str | Path) -> tuple[DevComponent, Path]:
    """Parse ``kuberep-component.yaml`` (or the directory holding it). Returns (spec, component dir)."""
    mf = resolve_manifest_path(path)
    try:
        data = yaml.safe_load(mf.read_text())
    except yaml.YAMLError as exc:
        raise ConfigError(f"{mf.name}: invalid YAML: {exc}") from exc
    if not isinstance(data, dict):
        raise ConfigError(f"{mf.name}: expected a mapping at top level")
    if data.get("kind") != "DevComponent":
        raise ConfigError(f"{mf.name}: expected kind 'DevComponent', found '{data.get('kind')}'")
    try:
        comp = DevComponent.model_validate(data)
    except ValidationError as exc:
        raise ConfigError(format_validation_error(exc, mf.name)) from exc
    root = mf.parent
    for rel in comp.spec.manifests.paths + ([comp.spec.manifests.kustomize] if comp.spec.manifests.kustomize else []):
        if not (root / rel).exists():
            raise ConfigError(f"{mf.name}: manifests path '{rel}' does not exist in {root.name}/")
    img = comp.spec.image
    if img and img.build and not (root / img.context / img.dockerfile).is_file():
        raise ConfigError(f"{mf.name}: Dockerfile '{img.dockerfile}' not found in build context '{img.context}'")
    if comp.spec.test.definition and not (root / comp.spec.test.definition).is_file():
        raise ConfigError(f"{mf.name}: test.definition '{comp.spec.test.definition}' does not exist")
    return comp, root


def _collect_docs(comp: DevComponent, root: Path, kubeconfig: str | None) -> list[dict[str, Any]]:
    texts: list[tuple[str, str]] = []
    if comp.spec.manifests.kustomize:
        cmd = ["kubectl", "kustomize", str(root / comp.spec.manifests.kustomize)]
        if kubeconfig:  # kustomize never contacts the cluster; pass the env kubeconfig anyway
            cmd[1:1] = ["--kubeconfig", kubeconfig]
        texts.append((comp.spec.manifests.kustomize, tools.run(cmd, quiet=True).stdout))
    for rel in comp.spec.manifests.paths:
        p = root / rel
        files = sorted(f for f in p.rglob("*") if f.suffix in (".yaml", ".yml")) if p.is_dir() else [p]
        texts += [(str(f.relative_to(root)), f.read_text()) for f in files]
    docs: list[dict[str, Any]] = []
    for src, text in texts:
        try:
            loaded = [d for d in yaml.safe_load_all(text) if d]
        except yaml.YAMLError as exc:
            raise ConfigError(f"{src}: invalid YAML: {exc}") from exc
        for d in loaded:
            if d.get("kind", "").endswith("List") and isinstance(d.get("items"), list):
                docs += d["items"]
                continue
            if not (isinstance(d, dict) and d.get("apiVersion") and d.get("kind") and
                    (d.get("metadata") or {}).get("name")):
                raise ConfigError(f"{src}: every manifest needs apiVersion, kind and metadata.name")
            docs.append(d)
    if not docs:
        raise ConfigError(f"component '{comp.metadata.name}': manifests are empty")
    return docs


def _image_repo(image: str) -> str:
    image = image.split("@", 1)[0]
    last = image.rsplit("/", 1)
    if ":" in last[-1]:
        image = image[: image.rfind(":")]
    return image


def render(comp: DevComponent, root: Path, image_ref: str | None = None,
           kubeconfig: str | None = None) -> dict[str, Any]:
    """Render the effective manifests. Returns {crds: [docs], resources: [docs], crd_names, images, sha256}."""
    docs = _collect_docs(comp, root, kubeconfig)
    ns = comp.spec.namespace
    labels = {OWNED_LABEL_KEY: OWNED_LABEL_VALUE, COMPONENT_LABEL: comp.metadata.name}
    substituted = 0
    crds: list[dict[str, Any]] = []
    resources: list[dict[str, Any]] = []
    for d in docs:
        meta = d.setdefault("metadata", {})
        if d["kind"] == "Namespace" and meta.get("name") == ns:
            continue  # KubeREP creates and labels spec.namespace itself (kubebuilder's config/ ships it too)
        obj_ns = meta.get("namespace")
        if obj_ns and obj_ns != ns:
            raise ConfigError(
                f"{d['kind']}/{meta['name']} declares namespace '{obj_ns}' but the component namespace is '{ns}'",
                hint="omit metadata.namespace in the manifests or make it match spec.namespace")
        meta["labels"] = {**(meta.get("labels") or {}), **labels}
        if d["kind"] == "Namespace":
            raise ConfigError(f"Namespace/{meta['name']}: do not ship Namespace objects other than spec.namespace "
                              f"('{ns}')",
                              hint="KubeREP creates and labels spec.namespace itself (and deletes it on undeploy)")
        tmpl = d.get("spec", {}).get("template", {}).get("spec") if d["kind"] in POD_TEMPLATE_KINDS else None
        if tmpl is not None:  # pods carry the component label too (selectors are untouched)
            tmeta = d["spec"]["template"].setdefault("metadata", {})
            tmeta["labels"] = {**(tmeta.get("labels") or {}), COMPONENT_LABEL: comp.metadata.name}
        if d["kind"] == "CronJob":
            tmpl = d.get("spec", {}).get("jobTemplate", {}).get("spec", {}).get("template", {}).get("spec")
        if d["kind"] == "Pod":
            tmpl = d.get("spec")
        if tmpl and comp.spec.image and image_ref:
            for c in (tmpl.get("containers") or []) + (tmpl.get("initContainers") or []):
                if _image_repo(str(c.get("image", ""))) == comp.spec.image.repository:
                    c["image"] = image_ref
                    c["imagePullPolicy"] = "IfNotPresent"  # the image exists only inside the kind node
                    substituted += 1
        (crds if d["kind"] == "CustomResourceDefinition" else resources).append(d)
    if comp.spec.image and image_ref and substituted == 0:
        raise ConfigError(
            f"no container in the manifests uses image repository '{comp.spec.image.repository}'",
            hint="set the container image to that repository (any tag) so KubeREP can substitute the built image")
    crd_names = sorted(set(comp.spec.crds) | {c["metadata"]["name"] for c in crds})
    crd_text = yaml.safe_dump_all(crds, sort_keys=False) if crds else ""
    res_text = yaml.safe_dump_all(resources, sort_keys=False)
    images = sorted({c.get("image", "") for d in resources for c in _containers(d)})
    return {"crds": crds, "resources": resources, "crd_names": crd_names, "crd_text": crd_text,
            "resources_text": res_text, "images": images, "substituted_containers": substituted,
            "sha256": hashlib.sha256((crd_text + "\n---\n" + res_text).encode()).hexdigest()}


def _containers(d: dict[str, Any]) -> list[dict[str, Any]]:
    spec = d.get("spec") or {}
    if d.get("kind") == "CronJob":
        spec = spec.get("jobTemplate", {}).get("spec", {})
    tmpl = spec.get("template", {}).get("spec") if d.get("kind") != "Pod" else spec
    if not tmpl:
        return []
    return list(tmpl.get("containers") or []) + list(tmpl.get("initContainers") or [])


def write_rendered(out: Path, rendered: dict[str, Any], record: dict[str, Any] | None = None) -> Path:
    if out.exists():
        shutil.rmtree(out)
    out.mkdir(parents=True)
    (out / "crds.yaml").write_text(rendered["crd_text"])
    (out / "resources.yaml").write_text(rendered["resources_text"])
    if record is not None:
        (out / "deployment.json").write_text(json.dumps(record, indent=2, sort_keys=True, default=str))
    return out


# --------------------------------------------------------------------------- image


def build_image(comp: DevComponent, root: Path) -> tuple[str, str, float]:
    """docker build; returns (image ref tagged by content, image ID, seconds)."""
    img = comp.spec.image
    assert img is not None
    t0 = time.monotonic()
    work_tag = f"{img.repository}:kuberep-build"
    cmd = ["docker", "build", "-t", work_tag, "-f", str(root / img.context / img.dockerfile)]
    for k, v in sorted(img.build_args.items()):
        cmd += ["--build-arg", f"{k}={v}"]
    cmd.append(str(root / img.context))
    try:
        tools.run(cmd, timeout=1800)
    except KubeREPError as exc:
        raise ComponentError(f"docker build of '{comp.metadata.name}' failed: {exc}",
                             hint="run the same `docker build` by hand to see the full log; builds that "
                                  "download packages may need proxy/CA configuration") from exc
    image_id = image_id_of(work_tag)
    ref = f"{img.repository}:{img.tag or 'sha-' + image_id.split(':', 1)[-1][:12]}"
    tools.run(["docker", "tag", work_tag, ref], quiet=True)
    return ref, image_id, time.monotonic() - t0


def image_id_of(ref: str) -> str:
    proc = tools.run(["docker", "image", "inspect", "--format", "{{.Id}}", ref], check=False, quiet=True)
    if proc.returncode != 0:
        raise ComponentError(f"image '{ref}' not found in the local Docker image store",
                             hint="build it first or set image.build: true in the component manifest")
    return proc.stdout.strip()


# --------------------------------------------------------------------------- deploy / undeploy


def deployments_dir(lab: Lab, name: str) -> Path:
    return lab.state.dir / "deployments" / name


def check_target(lab: Lab, comp: DevComponent) -> None:
    if Capability.REAL_CONTAINERS not in lab.capabilities:
        raise CapabilityError(
            f"cannot deploy '{comp.metadata.name}' to environment '{lab.name}' (backend '{lab.backend_name}'): "
            "it has no real container runtime, so a controller would never run",
            hint="use a kind-based profile, e.g. `kuberep up operator-dev`")
    if comp.spec.image and Capability.IMAGE_LOADING not in lab.capabilities:
        raise CapabilityError(
            f"backend '{lab.backend_name}' cannot load locally built images",
            hint="use a kind-based profile, or push the image to a registry the cluster can pull from "
                 "and drop spec.image")


def foreign_objects(kube: Any, rendered: dict[str, Any], namespace: str, name: str) -> list[str]:
    """Objects the deployment would overwrite that are not owned by this component (J-SEC-02).

    ``kubectl apply`` would silently take over a same-named CRD, ClusterRole or webhook of another
    component or of the cluster's owner, and ``undeploy`` would later delete it.
    """
    foreign = []
    for d in rendered["crds"] + rendered["resources"]:
        kind, obj = d["kind"], d["metadata"]["name"]
        proc = kube.kubectl("get", kind, obj, "-n", namespace, "--ignore-not-found",
                            "-o", "jsonpath={.metadata.labels}", check=False, timeout=60)
        if proc.returncode != 0:
            continue  # kind unknown to the server yet (CR of a CRD being installed): cannot exist
        out = proc.stdout.strip()
        if not out:
            continue
        labels = json.loads(out) if out.startswith("{") else {}
        if labels.get(COMPONENT_LABEL) != name:
            foreign.append(f"{kind}/{obj}")
    return foreign


def deploy(lab: Lab, path: str | Path, *, build: bool = True, wait: bool = True,
           timeout: float | None = None, dry_run: bool = False) -> dict[str, Any]:
    """Build, load, render, apply and wait for a component. Returns the deployment record.

    ``dry_run=True`` renders the effective manifests into ``<env dir>/deployments/<name>/rendered``
    without touching Docker or the cluster (the image reference is a placeholder then).
    """
    comp, root = load_component(path)
    name = comp.metadata.name
    check_target(lab, comp)
    if dry_run:
        ref = f"{comp.spec.image.repository}:{comp.spec.image.tag or 'sha-<image-id>'}" if comp.spec.image else None
        rendered = render(comp, root, ref)
        out = write_rendered(deployments_dir(lab, name) / "rendered", rendered)
        return {"name": name, "dry_run": True, "rendered_dir": str(out), "manifests_sha256": rendered["sha256"],
                "crds": rendered["crd_names"], "images": rendered["images"],
                "objects": [f"{d['kind']}/{d['metadata']['name']}" for d in rendered["crds"] + rendered["resources"]]}
    if lab.state.status != "ready":
        raise ConfigError(f"environment '{lab.name}' is not ready (status: {lab.state.status})",
                          hint=f"`kuberep up {lab.profile.metadata.name} --name {lab.name}` first")
    if lab.backend_name == "existing" and not lab.state.allow_component_install:
        raise SafetyError(f"deploying into the non-KubeREP cluster of environment '{lab.name}' is not allowed",
                          hint="register it with `kuberep up ... --allow-component-install`")
    t_all = time.monotonic()
    rec: dict[str, Any] = {"name": name, "namespace": comp.spec.namespace, "source_dir": str(root),
                           "component_sha256": hashlib.sha256(resolve_manifest_path(root).read_bytes()).hexdigest(),
                           "deployed_at": time.time()}
    image_ref = None
    if comp.spec.image:
        img = comp.spec.image
        if build and img.build:
            image_ref, image_id, secs = build_image(comp, root)
            rec["build_seconds"] = round(secs, 2)
        else:
            image_ref = f"{img.repository}:{img.tag or 'kuberep-build'}"
            image_id = image_id_of(image_ref)
            rec["build_seconds"] = None
        t0 = time.monotonic()
        load = getattr(lab.backend, "load_image", None)
        if load is None:
            raise CapabilityError(f"backend '{lab.backend_name}' has no image loader")
        load(image_ref)
        rec.update(image=image_ref, image_id=image_id, load_seconds=round(time.monotonic() - t0, 2))
    rendered = render(comp, root, image_ref, kubeconfig=lab.kubeconfig)
    out = deployments_dir(lab, name) / "rendered"
    write_rendered(out, rendered)
    rec.update(manifests_sha256=rendered["sha256"], rendered_dir=str(out), crds=rendered["crd_names"],
               images=rendered["images"],
               objects=[f"{d['kind']}/{d['metadata']['name']}" for d in rendered["crds"] + rendered["resources"]],
               deployments=list(comp.spec.readiness.deployments),
               controller=comp.spec.controller.model_dump(),
               test={"scenarios": comp.spec.test.scenarios,
                     "definition": str(root / comp.spec.test.definition) if comp.spec.test.definition else None})
    kube = lab.kube
    tmo = timeout or comp.spec.readiness.timeout
    if wait:
        rec["cluster_network_wait_seconds"] = round(wait_cluster_networking(lab, tmo), 2)
    clash = foreign_objects(kube, rendered, comp.spec.namespace, name)
    if clash:
        raise SafetyError(f"refusing to deploy '{name}': {len(clash)} object(s) already exist and are not owned by it: "
                          f"{', '.join(clash[:10])}",
                          hint="rename the objects, or remove the other owner's objects yourself")
    # spec.crds names that neither the manifests nor the cluster have yet. A controller may create them
    # when it starts, so they are not an error here: they are waited for after the apply, once the
    # Deployments are ready, for CRD_GRACE_SECONDS. Checked before anything is created.
    shipped = {c["metadata"]["name"] for c in rendered["crds"]}
    absent = [c for c in comp.spec.crds if c not in shipped and not _crd_exists(kube, c)]
    if absent:
        log.warning("CRD(s) %s in spec.crds are not in the manifests or the cluster yet; waiting %ss for them "
                    "after the apply (a controller may create them)", ", ".join(absent), CRD_GRACE_SECONDS)
        rec["crds_expected_from_controller"] = absent
    kube.ensure_namespace(comp.spec.namespace, labels={COMPONENT_LABEL: name})
    t0 = time.monotonic()
    if rendered["crds"]:
        kube.kubectl("apply", "-f", str(out / "crds.yaml"))
    if wait:
        for crd in rendered["crd_names"]:
            if crd not in absent:
                kube.wait_for(f"CRD {crd} Established", lambda c=crd: _crd_established(kube, c), tmo, interval=0.5)
    kube.kubectl("apply", "-n", comp.spec.namespace, "-f", str(out / "resources.yaml"))
    rec["apply_seconds"] = round(time.monotonic() - t0, 2)
    if wait:
        t0 = time.monotonic()
        for dep in comp.spec.readiness.deployments:
            try:
                kube.wait_for(f"deployment {comp.spec.namespace}/{dep} available",
                              lambda d=dep: kube.deployment_ready(comp.spec.namespace, d), tmo, interval=1.0)
            except ComponentError as exc:
                # outside the env dir, so the evidence survives `kuberep down` / a with-Lab exit
                diag = Path(lab.results_dir) / f"deploy-failed-{name}-{time.strftime('%Y%m%d-%H%M%S')}"
                kube.dump_diagnostics(diag, namespaces=[comp.spec.namespace, "kube-system"])
                raise ComponentError(f"{exc}", hint=f"pod logs and events were written to {tools.redact(str(diag))}; "
                                                    f"also try `kuberep logs -n {comp.spec.namespace} -l "
                                                    f"{COMPONENT_LABEL}={name}`") from exc
        for crd in absent:
            try:
                kube.wait_for(f"CRD {crd} Established", functools.partial(_crd_established, kube, crd),
                              CRD_GRACE_SECONDS, interval=0.5)
            except ComponentError as exc:
                raise ComponentError(
                    f"CRD {crd} listed in spec.crds does not exist {CRD_GRACE_SECONDS}s after the Deployments became "
                    f"ready: it is not in the manifests, and neither the cluster nor the controller created it",
                    hint="add the CRD manifest to manifests.paths, install it first, or fix the name "
                         "(<plural>.<group>)") from exc
        rec["ready_seconds"] = round(time.monotonic() - t0, 2)
    rec["total_seconds"] = round(time.monotonic() - t_all, 2)
    (out / "deployment.json").write_text(json.dumps(rec, indent=2, sort_keys=True, default=str))
    log.info("deployed %s (%s) in %.1fs", name, image_ref or "no image", rec["total_seconds"])
    return rec


def wait_cluster_networking(lab: Lab, timeout: float) -> float:
    """Wait until in-cluster service networking works (CoreDNS available needs kube-proxy + CNI).

    A controller reaches the API through the ``kubernetes`` Service IP, which only works once
    kube-proxy runs. On hosts out of inotify instances kube-proxy crash-loops with "too many open
    files" - report that explicitly instead of a generic controller readiness timeout.
    """
    kube = lab.kube
    try:
        return kube.wait_for("kube-system/coredns available (cluster service networking)",
                             lambda: kube.deployment_ready("kube-system", "coredns"), timeout, interval=1.0)
    except ComponentError as exc:
        hint = "check `kuberep logs -n kube-system -l k8s-app=kube-proxy` and `kuberep diagnostics`"
        proc = kube.kubectl("logs", "-n", "kube-system", "-l", "k8s-app=kube-proxy", "--previous", "--tail=20",
                            check=False, timeout=60)
        if "too many open files" in (proc.stdout + proc.stderr):
            hint = ("kube-proxy crash-loops with 'too many open files': the container host is out of inotify "
                    "instances (many kind clusters?). Delete unused clusters or raise fs.inotify.max_user_instances "
                    "/ max_user_watches in the Docker VM, then retry")
        raise ComponentError(f"cluster networking not ready: {exc}", hint=hint) from exc


def _crd_exists(kube: Any, name: str) -> bool:
    from kubernetes.client.rest import ApiException

    try:
        kube.ext.read_custom_resource_definition(name)
    except ApiException as exc:
        if exc.status == 404:
            return False
        raise
    return True


def _crd_established(kube: Any, name: str) -> bool:
    from kubernetes.client.rest import ApiException

    try:
        crd = kube.ext.read_custom_resource_definition(name)
    except ApiException as exc:
        if exc.status == 404:
            return False
        raise
    return any(c.type == "Established" and c.status == "True" for c in (crd.status.conditions or []))


def undeploy(lab: Lab, name: str, *, keep_crds: bool = False, timeout: float = 180) -> dict[str, Any]:
    """Delete everything a previous deploy applied (from the rendered manifests) and its namespace."""
    rec = next((d for d in lab.state.deployed if d.get("name") == name), None)
    if rec is None:
        deployed = ", ".join(d.get("name", "?") for d in lab.state.deployed) or "(none)"
        raise ConfigError(f"component '{name}' is not deployed in environment '{lab.name}'",
                          hint=f"deployed components: {deployed}")
    kube = lab.kube
    out = Path(rec["rendered_dir"])
    t0 = time.monotonic()
    if (out / "resources.yaml").exists():
        kube.kubectl("delete", "-n", rec["namespace"], "-f", str(out / "resources.yaml"), "--ignore-not-found",
                     f"--timeout={int(timeout)}s", check=False, timeout=timeout + 60)
    if not keep_crds and (out / "crds.yaml").exists() and (out / "crds.yaml").read_text().strip():
        kube.kubectl("delete", "-f", str(out / "crds.yaml"), "--ignore-not-found", f"--timeout={int(timeout)}s",
                     check=False, timeout=timeout + 60)
    try:
        ns = kube.core.read_namespace(rec["namespace"])
        if (ns.metadata.labels or {}).get(COMPONENT_LABEL) == name:
            kube.kubectl("delete", "namespace", rec["namespace"], "--ignore-not-found", f"--timeout={int(timeout)}s",
                         check=False, timeout=timeout + 60)
    except Exception:  # noqa: BLE001 - already gone
        pass
    if os.path.isdir(out.parent):
        shutil.rmtree(out.parent, ignore_errors=True)
    return {"name": name, "removed": rec.get("objects", []), "kept_crds": keep_crds,
            "seconds": round(time.monotonic() - t0, 2)}
