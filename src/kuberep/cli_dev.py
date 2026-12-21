"""Operator / controller development commands: ``kuberep deploy``, ``undeploy``, ``test``."""

from __future__ import annotations

from pathlib import Path
from typing import Annotated

import typer

from . import deploy as _deploy_mod  # noqa: F401 - registers the DevComponent schema kind
from .scenarios import reconciliation as _reconciliation_mod  # noqa: F401 - registers ReconciliationTest

EnvOpt = Annotated[str | None, typer.Option("--env", "-e", help="environment name (default: the only/current one)")]
JsonOpt = Annotated[bool, typer.Option("--json", help="machine-readable JSON output")]


def register(app: typer.Typer) -> None:
    from .cli import _lab, _out, _params
    from .tools import redact

    @app.command("deploy")
    def deploy_cmd(
        path: Annotated[Path, typer.Argument(help="component directory with a kuberep-component.yaml")],
        env: EnvOpt = None,
        no_build: Annotated[bool, typer.Option("--no-build", help="reuse the last built image")] = False,
        no_wait: Annotated[bool, typer.Option("--no-wait", help="do not wait for CRDs/deployments")] = False,
        timeout: Annotated[float | None, typer.Option("--timeout", help="readiness timeout (s)")] = None,
        dry_run: Annotated[bool, typer.Option("--dry-run", help="only render the effective manifests")] = False,
        as_json: JsonOpt = False,
    ) -> None:
        """Build the component image, kind-load it, apply CRDs + manifests and wait until ready."""
        lab = _lab(env)
        rec = lab.deploy(path, build=not no_build, wait=not no_wait, timeout=timeout, dry_run=dry_run)
        shown = {k: redact(v) if isinstance(v, str) else v for k, v in rec.items()}
        if as_json:
            _out(shown, True)
            return
        if dry_run:
            typer.echo(f"rendered {len(rec['objects'])} objects to {shown['rendered_dir']}")
            for o in rec["objects"]:
                typer.echo(f"  {o}")
            return
        typer.echo(f"deployed {rec['name']} to environment '{lab.name}' (namespace {rec['namespace']}) "
                   f"in {rec['total_seconds']}s")
        if rec.get("image"):
            typer.echo(f"  image:     {rec['image']}  ({rec['image_id'][:19]}...)  "
                       f"build {rec.get('build_seconds')}s, kind load {rec['load_seconds']}s")
        typer.echo(f"  manifests: {shown['rendered_dir']}  sha256 {rec['manifests_sha256'][:16]}...")
        typer.echo(f"  objects:   {', '.join(rec['objects'])}")
        if (rec.get("test") or {}).get("scenarios"):
            typer.echo(f"  next:      kuberep test   (scenarios: {', '.join(rec['test']['scenarios'])})")

    @app.command("init")
    def init_cmd(
        path: Annotated[Path, typer.Argument(help="component directory (Dockerfile and manifests)")] = Path("."),
        name: Annotated[str | None, typer.Option("--name", help="component name (default: first Deployment)")] = None,
        force: Annotated[bool, typer.Option("--force", help="overwrite an existing kuberep-component.yaml")] = False,
        stdout: Annotated[bool, typer.Option("--stdout", help="print it instead of writing the file")] = False,
    ) -> None:
        """Write a kuberep-component.yaml derived from the directory's manifests (for `kuberep deploy`)."""
        from .deploy import MANIFEST_FILE
        from .errors import ConfigError
        from .scaffold import scaffold

        text = scaffold(path, name)
        if stdout:
            typer.echo(text, nl=False)
            return
        target = path / MANIFEST_FILE
        if target.exists() and not force:
            raise ConfigError(f"{target} already exists", hint="pass --force to overwrite, or --stdout to compare")
        target.write_text(text)
        typer.echo(f"wrote {target}; review it, then: kuberep deploy {path} -e ENV")

    @app.command("undeploy")
    def undeploy_cmd(
        name: Annotated[str, typer.Argument(help="deployed component name (see `kuberep status`)")],
        env: EnvOpt = None,
        keep_crds: Annotated[bool, typer.Option("--keep-crds", help="leave the CRDs installed")] = False,
        as_json: JsonOpt = False,
    ) -> None:
        """Remove a deployed component (its objects, CRDs and namespace)."""
        out = _lab(env).undeploy(name, keep_crds=keep_crds)
        _out(out if as_json else f"undeployed {name} ({len(out['removed'])} objects) in {out['seconds']}s", as_json)

    @app.command("test")
    def test_cmd(
        component: Annotated[str | None, typer.Argument(help="deployed component (default: all deployed)")] = None,
        env: EnvOpt = None,
        scenario: Annotated[list[str] | None, typer.Option("--scenario", "-s",
                                                           help="override the component's declared scenarios")] = None,
        param: Annotated[list[str] | None, typer.Option("--param", "-p", help="scenario parameter KEY=VALUE")] = None,
        results: Annotated[Path, typer.Option("--results", help="artifact base directory")] = Path("./results"),
        as_json: JsonOpt = False,
    ) -> None:
        """Run the scenarios deployed components declare (spec.test.scenarios); exit 1 if any fails."""
        lab = _lab(env)
        lab.results_dir = results
        res = lab.test(component, scenarios=scenario or None, parameters=_params(param))
        if as_json:
            _out([r.summary_dict() for r in res], True)
        else:
            for r in res:
                typer.echo(r.summary())
            failed = [r.name for r in res if not r.ok]
            typer.echo(f"{len(res) - len(failed)}/{len(res)} scenario runs succeeded"
                       + (f"; failed: {', '.join(failed)}" if failed else ""))
        if any(not r.ok for r in res):
            raise typer.Exit(1)
