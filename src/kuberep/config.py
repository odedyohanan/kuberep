"""Typed, versioned configuration models (pydantic v2).

API group/version: ``kuberep.dev/v1alpha1``. Kinds: Profile, Topology, Component, Scenario,
Trace, Experiment. JSON Schema for each kind is exported by ``kuberep schema KIND``.
"""

from __future__ import annotations

import copy
import re
from enum import Enum
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

from .errors import ConfigError

API_VERSION = "kuberep.dev/v1alpha1"


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)


class Capability(str, Enum):
    """Capabilities a backend may provide and scenarios/components may require."""

    REAL_CONTAINERS = "real-containers"  # pods actually run containers
    REAL_NETWORK = "real-network"  # real pod-to-pod data plane traffic can be measured
    VIRTUAL_NODES = "virtual-nodes"  # KWOK fake nodes
    POD_LIFECYCLE_SIMULATION = "pod-lifecycle-simulation"  # KWOK stages drive pod phases
    VIRTUAL_GPUS = "virtual-gpus"  # GPU capacity advertised as extended resources only
    CONTROL_PLANE = "control-plane"  # real kube-apiserver / scheduler / controllers
    IMAGE_LOADING = "image-loading"  # locally built images can be loaded into nodes
    STOP_START = "stop-start"


class Status(str, Enum):
    VALIDATED = "validated"
    PARTIALLY_VALIDATED = "partially-validated"
    EXPERIMENTAL = "experimental"
    PLANNED = "planned"
    BLOCKED = "blocked"


class Metadata(Strict):
    name: str = Field(pattern=r"^[a-z0-9]([a-z0-9.-]{0,61}[a-z0-9])?$")  # also used in paths (J-SEC-06)
    description: str = ""
    labels: dict[str, str] = Field(default_factory=dict)


# Kubernetes qualified names (label/taint/resource keys) and label values. Validated so catalog or
# experiment input can never be interpreted as a command-line flag (e.g. a label key "--kubeconfig").
_QNAME = re.compile(r"^([a-z0-9]([-a-z0-9.]{0,251}[a-z0-9])?/)?[A-Za-z0-9]([-A-Za-z0-9_.]{0,61}[A-Za-z0-9])?$")
_LVALUE = re.compile(r"^([A-Za-z0-9]([-A-Za-z0-9_.]{0,61}[A-Za-z0-9])?)?$")


def _check_key(k: str, what: str) -> str:
    if not _QNAME.match(k):
        raise ValueError(f"invalid {what} '{k}' (must be a Kubernetes qualified name)")
    return k


def _check_value(v: str, what: str) -> str:
    if not _LVALUE.match(v):
        raise ValueError(f"invalid {what} '{v}' (must be a Kubernetes label value)")
    return v


class Taint(Strict):
    key: str
    value: str = ""
    effect: Literal["NoSchedule", "PreferNoSchedule", "NoExecute"] = "NoSchedule"

    @model_validator(mode="after")
    def _safe(self) -> Taint:
        _check_key(self.key, "taint key")
        _check_value(self.value, "taint value")
        return self


class NodePool(Strict):
    """A group of identical nodes. ``kind: real`` -> kind container nodes; ``virtual`` -> KWOK nodes.

    cpu / memory / gpus describe *advertised capacity* (allocatable). For virtual nodes these are
    simulated capacity only - nothing executes on them.
    """

    name: str
    kind: Literal["real", "virtual"] = "virtual"
    count: int = Field(1, ge=0, le=5000)
    cpu: str = "8"
    memory: str = "32Gi"
    pods: int = 110
    gpus: int = Field(0, ge=0)
    gpu_resource: str = "nvidia.com/gpu"
    gpu_model: str | None = None
    zone: str | None = None
    labels: dict[str, str] = Field(default_factory=dict)
    taints: list[Taint] = Field(default_factory=list)
    extended_resources: dict[str, str] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _safe_labels(self) -> NodePool:
        for k, v in self.labels.items():
            _check_key(k, "label key")
            _check_value(v, "label value")
        for k in self.extended_resources:
            _check_key(k, "extended resource")
        _check_key(self.gpu_resource, "gpu_resource")
        for v, what in ((self.zone, "zone"), (self.gpu_model, "gpu_model")):
            if v is not None:
                _check_value(v, what)
        return self

    @field_validator("name")
    @classmethod
    def _dns(cls, v: str) -> str:
        import re

        if not re.match(r"^[a-z0-9]([-a-z0-9]*[a-z0-9])?$", v):
            raise ValueError("pool name must be a DNS label")
        return v


class TopologySpec(Strict):
    pools: list[NodePool]

    @model_validator(mode="after")
    def _unique(self) -> TopologySpec:
        names = [p.name for p in self.pools]
        if len(names) != len(set(names)):
            raise ValueError(f"duplicate pool names: {names}")
        return self

    @property
    def real_pools(self) -> list[NodePool]:
        return [p for p in self.pools if p.kind == "real"]

    @property
    def virtual_pools(self) -> list[NodePool]:
        return [p for p in self.pools if p.kind == "virtual"]

    def total(self, kind: str | None = None) -> int:
        return sum(p.count for p in self.pools if kind is None or p.kind == kind)


class Topology(Strict):
    apiVersion: Literal["kuberep.dev/v1alpha1"] = API_VERSION
    kind: Literal["Topology"] = "Topology"
    metadata: Metadata
    spec: TopologySpec


class TopologyRef(Strict):
    """Reference a catalog topology and override pool fields: ``parameters: {gpu-a100.count: 4}``.

    The short form ``{pool: N}`` sets the pool count.
    """

    profile: str | None = None
    parameters: dict[str, Any] = Field(default_factory=dict)
    inline: TopologySpec | None = None


class InstallSpec(Strict):
    # external: runs next to the cluster (Docker Compose), driven by a registered handler
    # (kuberep.components.external), e.g. Prometheus + Grafana outside the cluster under test.
    type: Literal["helm", "manifest", "builtin", "external"]
    handler: str | None = None  # external only
    chart: str | None = None
    repo: str | None = None
    version: str | None = None
    release: str | None = None
    values: dict[str, Any] = Field(default_factory=dict)
    urls: list[str] = Field(default_factory=list)
    sha256: list[str] = Field(default_factory=list)  # per URL; verified before apply (J-SEC-08)
    server_side: bool = False
    timeout: int = 600


class ReadinessSpec(Strict):
    deployments: list[str] = Field(default_factory=list)  # names in component namespace
    crds: list[str] = Field(default_factory=list)
    webhooks: list[str] = Field(default_factory=list)  # services that must have endpoints
    timeout: int = 300


class UninstallSpec(Strict):
    crds: list[str] = Field(default_factory=list)
    crd_groups: list[str] = Field(default_factory=list)
    webhook_configurations: list[str] = Field(default_factory=list)
    namespaces: list[str] = Field(default_factory=list)
    cluster_scoped: list[str] = Field(default_factory=list)  # "kind/name"


class ComponentSpec(Strict):
    upstream: str
    version: str
    license: str = ""
    namespace: str | None = None
    install: InstallSpec
    images: list[str] = Field(default_factory=list)
    requires_capabilities: list[Capability] = Field(default_factory=list)
    depends_on: list[str] = Field(default_factory=list)
    conflicts: list[str] = Field(default_factory=list)
    readiness: ReadinessSpec = Field(default_factory=ReadinessSpec)
    functional_check: str | None = None  # name in kuberep.components.checks registry
    uninstall: UninstallSpec = Field(default_factory=UninstallSpec)
    platforms_validated: list[str] = Field(default_factory=list)
    limitations: list[str] = Field(default_factory=list)


class Component(Strict):
    apiVersion: Literal["kuberep.dev/v1alpha1"] = API_VERSION
    kind: Literal["Component"] = "Component"
    metadata: Metadata
    status: Status = Status.EXPERIMENTAL
    spec: ComponentSpec


CONTROL_PLANE_COMPONENTS = ("kube-apiserver", "kube-controller-manager", "kube-scheduler")
# Flags KubeREP or the backend tool sets itself; overriding them would break the environment.
RESERVED_CONTROL_PLANE_ARGS = frozenset({
    "kubeconfig", "config", "authentication-kubeconfig", "authorization-kubeconfig", "bind-address",
    "secure-port", "advertise-address", "etcd-servers", "client-ca-file", "tls-cert-file",
    "tls-private-key-file", "service-account-key-file", "service-account-private-key-file",
    "service-account-signing-key-file", "service-account-issuer", "cluster-signing-cert-file",
    "cluster-signing-key-file", "root-ca-file", "leader-elect",
})
_ARG_NAME = re.compile(r"^[a-z][a-z0-9-]*$")


def check_control_plane_args(value: Any) -> dict[str, dict[str, str]]:
    """Validate ``spec.control_plane_args``: component -> {flag name (no dashes): value}."""
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise ValueError("must map a component name to its flags")
    out: dict[str, dict[str, str]] = {}
    for comp, flags in value.items():
        if comp not in CONTROL_PLANE_COMPONENTS:
            raise ValueError(f"unknown component {comp!r}; expected one of {', '.join(CONTROL_PLANE_COMPONENTS)}")
        if not isinstance(flags, dict):
            raise ValueError(f"{comp}: must map flag names to values")
        out[comp] = {}
        for name, val in flags.items():
            if not isinstance(name, str) or not _ARG_NAME.match(name):
                raise ValueError(f"{comp}: flag {name!r} must be a bare flag name such as kube-api-qps")
            if name in RESERVED_CONTROL_PLANE_ARGS:
                raise ValueError(f"{comp}: flag {name!r} is set by KubeREP and cannot be overridden")
            if isinstance(val, bool):
                val = "true" if val else "false"
            if not isinstance(val, (str, int, float)):
                raise ValueError(f"{comp}.{name}: value must be a string or a number")
            text = str(val)
            if "\n" in text or "\r" in text:
                raise ValueError(f"{comp}.{name}: value must be one line")
            out[comp][name] = text
    return out


class ProfileSpec(Strict):
    # Set on a resolved profile that was declared with ``spec.extends: <parent>`` (see
    # ``kuberep.catalog.merge_profile``). A declared child may omit every field its parent provides.
    extends: str | None = None
    backend: Literal["kind", "kwok", "hybrid", "existing"]
    kubernetes_version: str | None = Field(None, pattern=r"^v?\d+\.\d+(\.\d+)?$")  # e.g. "v1.33.1"; None -> backend default
    intended_use: str = ""
    topology: TopologyRef
    components: list[str] = Field(default_factory=list)
    optional_components: list[str] = Field(default_factory=list)
    scheduling_stack: str | None = None
    supported_stacks: list[str] = Field(default_factory=list)
    scenarios: list[str] = Field(default_factory=list)
    workload_sources: list[str] = Field(default_factory=list)
    collectors: list[str] = Field(default_factory=lambda: ["kubernetes-events"])
    # Extra flags for the control plane KubeREP creates (kwok, kind, hybrid), applied at creation:
    # {kube-scheduler: {kube-api-qps: "5000"}}. Ignored with a warning on the existing backend.
    control_plane_args: dict[str, dict[str, str]] = Field(default_factory=dict)
    # Python files in the defining catalog directory's plugins/ folder, imported only when this
    # profile is used (kuberep.plugins). A child profile's plugins are added to its parent's.
    plugins: list[str] = Field(default_factory=list)
    resources: dict[str, str] = Field(default_factory=dict)  # measured footprint
    platforms_validated: list[str] = Field(default_factory=list)
    reset_strategy: Literal["namespace"] = "namespace"  # per-run reset; whole-env recreation: stack switch strategy
    limitations: list[str] = Field(default_factory=list)
    validation_evidence: str | None = None

    @field_validator("control_plane_args", mode="before")
    @classmethod
    def _control_plane_args(cls, v: Any) -> dict[str, dict[str, str]]:
        return check_control_plane_args(v)


class Profile(Strict):
    apiVersion: Literal["kuberep.dev/v1alpha1"] = API_VERSION
    kind: Literal["Profile"] = "Profile"
    metadata: Metadata
    status: Status = Status.EXPERIMENTAL
    spec: ProfileSpec


class ParameterSpec(Strict):
    type: Literal["int", "float", "str", "bool", "list", "dict"] = "str"
    default: Any = None
    description: str = ""
    minimum: float | None = None
    maximum: float | None = None
    choices: list[Any] | None = None


class ScenarioSpec(Strict):
    type: str = Field(pattern=r"^[a-z][a-z0-9-]*$")  # runner TYPE; checked against registered runners
    description: str = ""
    requires_capabilities: list[Capability] = Field(default_factory=list)
    requires_components: list[str] = Field(default_factory=list)
    parameters: dict[str, ParameterSpec] = Field(default_factory=dict)
    expected_observations: list[str] = Field(default_factory=list)
    completion: str = ""
    timeout: int = 300
    metrics: list[str] = Field(default_factory=list)
    cleanup: str = "delete run-labelled objects in the workload namespace"
    smoke: dict[str, Any] = Field(default_factory=dict)  # parameter overrides for a smoke variant


class Scenario(Strict):
    apiVersion: Literal["kuberep.dev/v1alpha1"] = API_VERSION
    kind: Literal["Scenario"] = "Scenario"
    metadata: Metadata
    status: Status = Status.EXPERIMENTAL
    spec: ScenarioSpec

    def resolve_parameters(self, overrides: dict[str, Any] | None, smoke: bool = False) -> dict[str, Any]:
        params = {k: v.default for k, v in self.spec.parameters.items()}
        if smoke:
            params.update(self.spec.smoke)
        for k, v in (overrides or {}).items():
            if k not in self.spec.parameters:
                raise ConfigError(
                    f"scenario '{self.metadata.name}' has no parameter '{k}'",
                    hint=f"valid parameters: {', '.join(sorted(self.spec.parameters)) or '(none)'}",
                )
            params[k] = v
        for k, spec in self.spec.parameters.items():
            v = params.get(k)
            if v is None:
                continue
            try:
                if spec.type == "int":
                    if isinstance(v, bool) or (isinstance(v, float) and not v.is_integer()):
                        raise ValueError("not an integer")
                    v = int(v)
                elif spec.type == "float":
                    if isinstance(v, bool):
                        raise ValueError("not a number")
                    v = float(v)
                elif spec.type == "bool":
                    if isinstance(v, str):
                        if v.lower() not in ("1", "0", "true", "false", "yes", "no"):
                            raise ValueError("not a boolean")
                        v = v.lower() in ("1", "true", "yes")
                    elif not isinstance(v, bool):
                        raise ValueError("not a boolean")
            except (TypeError, ValueError) as exc:
                raise ConfigError(f"parameter '{k}' must be {spec.type}, got {v!r}") from exc
            if spec.minimum is not None and isinstance(v, int | float) and v < spec.minimum:
                raise ConfigError(f"parameter '{k}'={v} below minimum {spec.minimum}")
            if spec.maximum is not None and isinstance(v, int | float) and v > spec.maximum:
                raise ConfigError(
                    f"parameter '{k}'={v} above maximum {spec.maximum}",
                    hint="raise the bound in a custom scenario if you really want a larger run",
                )
            if spec.choices is not None and v not in spec.choices:
                raise ConfigError(f"parameter '{k}'={v!r} not one of {spec.choices}")
            params[k] = v
        return params


# ---------------------------------------------------------------- traces


class TraceColumn(Strict):
    name: str
    type: str = "str"
    unit: str = ""
    description: str = ""


class TraceSource(Strict):
    """Where the raw trace bytes come from. Exactly one of ``file`` (bundled, relative to the
    catalog file's directory) or ``url`` (remote, fetched only on explicit request)."""

    file: str | None = None
    url: str | None = None
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    size_bytes: int | None = Field(None, ge=0)
    compression: Literal["none", "gzip", "tar.gz"] = "none"
    member: str | None = None  # file inside a tar.gz archive
    header: bool = True  # first line is a header row
    columns: list[str] = Field(default_factory=list)  # column names when header is False

    @model_validator(mode="after")
    def _one(self) -> TraceSource:
        if bool(self.file) == bool(self.url):
            raise ValueError("exactly one of 'file' (bundled) or 'url' (remote) is required")
        if self.compression == "tar.gz" and not self.member:
            raise ValueError("compression 'tar.gz' needs 'member' (file inside the archive)")
        if not self.header and not self.columns:
            raise ValueError("headerless sources must list 'columns'")
        return self


class TraceSpec(Strict):
    format: str  # adapter name in kuberep.traces.adapters
    dataset: str  # upstream dataset name
    version: str  # dataset version / release
    homepage: str = ""
    license: str  # SPDX id where one exists
    license_url: str = ""
    redistributable: bool = False  # may the raw bytes be bundled in this repository?
    attribution: str
    citation: str = ""
    source: TraceSource
    excerpt: str = ""  # how a bundled excerpt was derived from the upstream file
    schema_: list[TraceColumn] = Field(default_factory=list, alias="schema")
    options: dict[str, Any] = Field(default_factory=dict)  # adapter options (filters, reference units)
    normalization: dict[str, Any] = Field(default_factory=dict)  # trace-specific normalization defaults
    assumptions: list[str] = Field(default_factory=list)


class Trace(Strict):
    apiVersion: Literal["kuberep.dev/v1alpha1"] = API_VERSION
    kind: Literal["Trace"] = "Trace"
    metadata: Metadata
    status: Status = Status.EXPERIMENTAL
    spec: TraceSpec


# ---------------------------------------------------------------- experiment


class EnvironmentSection(Strict):
    profile: str
    name: str | None = None  # environment name; default = profile name
    backend: Literal["kind", "kwok", "hybrid", "existing"] | None = None  # must match profile if set
    kubernetes_version: str | None = Field(None, pattern=r"^v?\d+\.\d+(\.\d+)?$")


class SchedulingSection(Strict):
    stack: str | None = None
    switch_strategy: Literal["in-place", "recreate"] = "in-place"


class WorkloadSection(Strict):
    source: Literal["synthetic", "trace", "file", "none"] = "synthetic"
    scenario: str
    trace: str | None = None
    file: str | None = None  # BatchWorkload JSON for source: file
    parameters: dict[str, Any] = Field(default_factory=dict)
    seed: int | None = None


class ExecutionSection(Strict):
    timeout: int | None = Field(None, gt=0)
    reset_before_run: bool = True
    smoke: bool = False
    keep_environment: bool = True


class ObservabilitySection(Strict):
    collectors: list[str] | None = None


class ArtifactsSection(Strict):
    directory: str = "./results"


class Experiment(Strict):
    apiVersion: Literal["kuberep.dev/v1alpha1"] = API_VERSION
    kind: Literal["Experiment"] = "Experiment"
    metadata: Metadata
    environment: EnvironmentSection
    topology: TopologyRef | None = None
    scheduling: SchedulingSection = Field(default_factory=SchedulingSection)
    workload: WorkloadSection
    execution: ExecutionSection = Field(default_factory=ExecutionSection)
    observability: ObservabilitySection = Field(default_factory=ObservabilitySection)
    artifacts: ArtifactsSection = Field(default_factory=ArtifactsSection)


KINDS: dict[str, type[BaseModel]] = {
    "Profile": Profile,
    "Topology": Topology,
    "Component": Component,
    "Scenario": Scenario,
    "Trace": Trace,
    "Experiment": Experiment,
}


def format_validation_error(exc: ValidationError, source: str) -> str:
    lines = [f"invalid configuration in {source}:"]
    for err in exc.errors():
        loc = ".".join(str(x) for x in err["loc"]) or "(root)"
        lines.append(f"  - {loc}: {err['msg']}")
    return "\n".join(lines)


def parse(data: dict[str, Any], source: str = "<config>", expect: str | None = None) -> Any:
    """Parse a mapping into its typed model, dispatching on ``kind``."""
    if not isinstance(data, dict):
        raise ConfigError(f"{source}: expected a mapping at top level")
    kind = data.get("kind")
    if expect and kind != expect:
        raise ConfigError(f"{source}: expected kind '{expect}', found '{kind}'")
    if data.get("apiVersion") != API_VERSION:
        raise ConfigError(
            f"{source}: unsupported apiVersion '{data.get('apiVersion')}'", hint=f"use {API_VERSION}"
        )
    model = KINDS.get(str(kind))
    if model is None:
        raise ConfigError(f"{source}: unknown kind '{kind}'", hint=f"one of {', '.join(KINDS)}")
    try:
        return model.model_validate(data)
    except ValidationError as exc:
        raise ConfigError(format_validation_error(exc, source)) from exc


def deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    """Recursive dict merge; lists and scalars in ``override`` replace those in ``base``."""
    out = copy.deepcopy(base)
    for k, v in override.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = deep_merge(out[k], v)
        else:
            out[k] = copy.deepcopy(v)
    return out


def apply_topology_parameters(spec: TopologySpec, params: dict[str, Any]) -> TopologySpec:
    """Apply ``{pool: count}`` or ``{pool.field: value}`` overrides, validating names."""
    data = spec.model_dump()
    pools = {p["name"]: p for p in data["pools"]}
    for key, value in params.items():
        pool, _, field = key.partition(".")
        field = field or "count"
        if pool not in pools:
            raise ConfigError(
                f"topology parameter '{key}': unknown pool '{pool}'", hint=f"pools: {', '.join(pools)}"
            )
        if field not in NodePool.model_fields:
            raise ConfigError(f"topology parameter '{key}': unknown pool field '{field}'")
        pools[pool][field] = value
    try:
        return TopologySpec.model_validate(data)
    except ValidationError as exc:
        raise ConfigError(format_validation_error(exc, "topology parameters")) from exc
