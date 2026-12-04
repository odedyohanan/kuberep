"""Structured exceptions. Every failure surfaced to users derives from KubeREPError."""

from __future__ import annotations


class KubeREPError(Exception):
    """Base class for all KubeREP errors."""

    exit_code = 1

    def __init__(self, message: str, *, hint: str | None = None) -> None:
        super().__init__(message)
        self.hint = hint

    def __str__(self) -> str:  # pragma: no cover - trivial
        base = super().__str__()
        return f"{base}\n  hint: {self.hint}" if self.hint else base


class ConfigError(KubeREPError):
    """Invalid profile / experiment / catalog configuration."""

    exit_code = 2


class CatalogError(ConfigError):
    """Unknown catalog entry or invalid catalog content."""


class CapabilityError(ConfigError):
    """Requested scenario/component needs capabilities the backend does not provide."""


class PrerequisiteError(KubeREPError):
    """A required external tool or runtime is missing or unusable."""

    exit_code = 3


class SafetyError(KubeREPError):
    """Refused to act because the target is not an environment owned by KubeREP."""

    exit_code = 4


class CommandError(KubeREPError):
    """An external command failed."""

    def __init__(self, cmd: list[str], returncode: int, stderr: str, stdout: str = "") -> None:
        self.cmd = cmd
        self.returncode = returncode
        self.stderr = stderr
        self.stdout = stdout
        tail = (stderr or stdout).strip().splitlines()[-15:]
        super().__init__(f"command failed (exit {returncode}): {' '.join(cmd)}\n" + "\n".join(tail))


class ComponentError(KubeREPError):
    """Component installation, readiness or functional verification failed."""


class ExperimentError(KubeREPError):
    """Scenario execution failed."""


class ExperimentTimeout(ExperimentError):
    """Scenario did not reach its completion condition within the timeout."""


class EnvironmentNotFound(KubeREPError):
    """No KubeREP environment with the requested name exists."""
