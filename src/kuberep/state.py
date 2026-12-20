"""On-disk environment state. Everything KubeREP owns lives under KUBEREP_HOME (default ~/.kuberep).

Each environment gets its own directory holding an isolated kubeconfig, so KubeREP never reads
or writes the user's default kubeconfig.
"""

from __future__ import annotations

import json
import os
import re
import time
import uuid
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path

from .errors import ConfigError, EnvironmentNotFound

NAME_RE = re.compile(r"^[a-z0-9]([-a-z0-9]{0,30}[a-z0-9])?$")
CLUSTER_PREFIX = "kuberep-"


def home() -> Path:
    return Path(os.environ.get("KUBEREP_HOME", Path.home() / ".kuberep")).expanduser()


def envs_dir() -> Path:
    return home() / "envs"


def validate_env_name(name: str) -> str:
    if not NAME_RE.match(name):
        raise ConfigError(
            f"invalid environment name '{name}'",
            hint="use lowercase letters, digits and '-', max 32 chars",
        )
    return name


@dataclass
class EnvState:
    """Persistent record of one KubeREP environment."""

    name: str
    profile: str
    backend: str
    cluster_name: str
    kubeconfig: str
    created_at: float = field(default_factory=time.time)
    status: str = "creating"  # creating | ready | stopped | failed | destroyed
    stack: str | None = None
    components: list[str] = field(default_factory=list)
    effective_profile: dict = field(default_factory=dict)
    deployed: list[dict] = field(default_factory=list)
    # Random id written into the cluster at creation (ConfigMap kube-system/kuberep-env) and
    # verified before KubeREP adopts or destroys it, so a same-named cluster created by another
    # KUBEREP_HOME (or by hand) is never mistaken for this environment.
    uid: str = field(default_factory=lambda: uuid.uuid4().hex)
    persistent: bool = True
    kubernetes_version: str | None = None
    context: str | None = None  # 'existing' backend: the registered context name
    allow_component_install: bool = False  # 'existing' backend opt-in
    component_owners: dict[str, str] = field(default_factory=dict)  # name -> kuberep | preexisting
    endpoints: dict[str, dict[str, str]] = field(default_factory=dict)  # external component -> {name: url}
    plugin_files: list[str] = field(default_factory=list)  # project plugins the profile listed (local paths)

    @property
    def dir(self) -> Path:
        return envs_dir() / self.name

    def save(self) -> None:
        # Owner-only: the env dir holds cluster-admin kubeconfigs (J-SEC-07).
        home().mkdir(mode=0o700, parents=True, exist_ok=True)
        self.dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        os.chmod(self.dir, 0o700)
        tmp = self.dir / "state.json.tmp"
        tmp.write_text(json.dumps(asdict(self), indent=2, sort_keys=True))
        tmp.replace(self.dir / "state.json")

    @classmethod
    def load(cls, name: str) -> EnvState:
        validate_env_name(name)  # never build paths from unvalidated names (J-SEC-05)
        path = envs_dir() / name / "state.json"
        if not path.exists():
            raise EnvironmentNotFound(
                f"no KubeREP environment named '{name}'", hint="run `kuberep status` to list environments"
            )
        return cls.from_dict(json.loads(path.read_text()))

    @classmethod
    def from_dict(cls, data: dict) -> EnvState:
        """Tolerant of unknown keys (newer state files) and missing ones (older state files)."""
        known = {f.name for f in fields(cls)}
        st = cls(**{k: v for k, v in data.items() if k in known})
        validate_env_name(st.name)  # a crafted state.json must not redirect `down` outside envs/
        return st

    @classmethod
    def exists(cls, name: str) -> bool:
        return (envs_dir() / name / "state.json").exists()

    @classmethod
    def list(cls) -> list[EnvState]:
        out: list[EnvState] = []
        if envs_dir().exists():
            for p in sorted(envs_dir().glob("*/state.json")):
                try:
                    out.append(cls.from_dict(json.loads(p.read_text())))
                except (ValueError, TypeError):
                    continue
        return out

    def remove(self) -> None:
        import shutil

        shutil.rmtree(self.dir, ignore_errors=True)


def current_env_file() -> Path:
    return home() / "current"


def set_current(name: str | None) -> None:
    home().mkdir(parents=True, exist_ok=True)
    if name is None:
        current_env_file().unlink(missing_ok=True)
    else:
        current_env_file().write_text(name)


def get_current() -> str | None:
    f = current_env_file()
    return f.read_text().strip() if f.exists() else None


def resolve_env(name: str | None) -> EnvState:
    """Resolve explicit name -> KUBEREP_ENV -> the single existing env -> 'current' marker."""
    name = name or os.environ.get("KUBEREP_ENV")
    if not name:
        envs = [e for e in EnvState.list() if e.status != "destroyed"]
        name = envs[0].name if len(envs) == 1 else get_current()
    if not name:
        raise EnvironmentNotFound(
            "no environment selected", hint="pass --env NAME or run `kuberep up PROFILE` first"
        )
    return EnvState.load(name)
