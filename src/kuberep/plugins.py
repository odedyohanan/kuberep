"""Project plugins: Python files a profile lists explicitly in ``spec.plugins``.

A catalog directory (usually the project's ``.kuberep/``) may hold a ``plugins/`` folder. A profile
names the files it needs::

    spec:
      plugins: [my_collector.py]

The files are imported only when that profile is used (``Lab`` creation or re-attach, or
``kuberep catalog validate``), never by catalog discovery, so looking at a cloned repository does
not run its code. Each file registers what it provides through the usual registries (collectors,
scenario runners, functional checks, stacks; see docs/extending.md).
"""

from __future__ import annotations

import hashlib
import importlib.util
import re
import sys
from pathlib import Path

from .errors import ConfigError

PLUGIN_DIRNAME = "plugins"
_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*\.py$")
_loaded: dict[str, str] = {}  # resolved path -> module name


def resolve_plugin_files(catalog_dir: Path, names: list[str], source: str) -> list[Path]:
    """Map ``spec.plugins`` names to files in ``<catalog_dir>/plugins/``; reject anything else."""
    base = (catalog_dir / PLUGIN_DIRNAME).resolve()
    out: list[Path] = []
    for name in names:
        if not isinstance(name, str) or not _NAME.match(name):
            raise ConfigError(f"{source}: plugin '{name}' must be a file name like 'my_plugin.py'",
                              hint=f"put the file in {PLUGIN_DIRNAME}/ next to profiles/")
        path = (base / name).resolve()
        if path.parent != base or not path.is_file():
            raise ConfigError(f"{source}: plugin file not found: {PLUGIN_DIRNAME}/{name}")
        out.append(path)
    return out


def load_plugin_files(paths: list[Path] | list[str]) -> list[str]:
    """Import each file once (by resolved path). Returns the module names."""
    names: list[str] = []
    for p in paths:
        path = Path(p).resolve()
        key = str(path)
        if key in _loaded:
            names.append(_loaded[key])
            continue
        if not path.is_file():
            raise ConfigError(f"plugin file not found: {path.name}",
                              hint="the profile lists a plugin that is no longer in its plugins/ folder")
        digest = hashlib.sha256(key.encode()).hexdigest()[:10]
        mod_name = f"kuberep_project_plugins.{path.stem}_{digest}"
        spec = importlib.util.spec_from_file_location(mod_name, path)
        if spec is None or spec.loader is None:  # pragma: no cover - defensive
            raise ConfigError(f"cannot import plugin {path.name}")
        module = importlib.util.module_from_spec(spec)
        sys.modules[mod_name] = module
        try:
            spec.loader.exec_module(module)
        except Exception as exc:
            sys.modules.pop(mod_name, None)
            raise ConfigError(f"plugin {path.name} failed to import: {type(exc).__name__}: {exc}") from exc
        _loaded[key] = mod_name
        names.append(mod_name)
    return names
