# ADR 0001: Python 3.11+, pydantic v2, Typer, official kubernetes client, uv

Status: accepted

Context: Python is the primary user API (scripts, notebooks, tests). Configuration must be typed,
versioned and produce clear validation errors and JSON Schema.

Decision: pydantic v2 models for every config kind (`kuberep.dev/v1alpha1`), Typer for the CLI,
the official `kubernetes` client for typed reads/watches, `kubectl`/`helm` subprocesses (always with
`--kubeconfig`) for applying upstream manifests and charts. uv for environments. Python floor 3.11
(available on the dev host; numpy deliberately avoided - stdlib `random` suffices for seeded generation).

Consequences: small dependency set (4 runtime deps). kubectl/helm/kind/kwokctl are external
prerequisites checked by `kuberep doctor`.
