# Working on KubeREP (contributors)

KubeREP is a Python CLI + SDK (`kuberep`, `kuberep.Lab`) that builds disposable local Kubernetes
environments (kind, KWOK) from catalog profiles and runs seeded experiments in them, for coding agents.
For *using* it, run `kuberep agent-guide`; `integrations/AGENTS.md` is that guide for users, not this file.

**Commands** (`make` lists them; CI runs `make check`): `make dev` (uv venv + `-e '.[dev]'`), `make check`
(= `make lint catalog test`, no clusters, ~20 s), `make fmt`, `make typecheck` (mypy, non-blocking,
105 known errors: add none), `make integration` (creates clusters), `make guide`.
One test: `.venv/bin/pytest -q tests/unit/test_scaffold.py -k kubebuilder`.

**Layout** (`src/kuberep/`): `cli.py` Typer app, `main()`; `cli_*.py` command groups · `lab.py` the `Lab` API ·
`execution.py` runs inside `Lab.run` · `config.py` pydantic models · `catalog/` YAML profiles, topologies,
components, scenarios, traces + loader · `backends/` kind, kwok, hybrid, existing · `scheduling/` stacks ·
`scenarios/` runners · `observe/` collectors, metrics · `workloads/` · `traces/` · `components/` install + checks ·
`deploy.py`, `scaffold.py` operator inner loop (`deploy`, `init`) · `safety.py`, `state.py`, `kube.py`, `tools.py`
isolation and external commands · `results.py`, `compare.py`, `verify.py`, `doctor.py`.
Tests: `tests/unit` (fakes, no cluster), `tests/integration` and `tests/acceptance` (clusters; skipped by default).
`benchmarks/` agent-cost benchmarks with committed results.

**How to extend** (each is a section of `docs/extending.md`):
- profile / topology / scenario YAML: "User catalog directories"; built-ins in `src/kuberep/catalog/`.
- scheduling stack: "Adding a scheduling stack"; `scheduling/base.py` `SchedulingStack`, `scheduling.register`.
- scenario runner: "Adding a scenario runner"; `scenarios/base.py` `ScenarioRunner`, `@register_runner`.
- collector: "Adding a collector"; `observe/collectors.py` `Collector`, `@register_collector`. A built-in one goes
  in that file, plus a row in the doc's built-in table.
- component check: "Adding a component functional check"; `components/__init__.py` `@functional_check`.
- CLI command: "Adding CLI commands"; a `src/kuberep/cli_<name>.py` with `register(app)`.

**Do not read**: `initial-prompt.md` (75 KB, historical), `results/`, `uv.lock`, `.handoff/`, `.venv*`.

**Invariants**: every object KubeREP creates carries `kuberep.dev/owned-by=kuberep` and cleanup deletes only
labelled objects (`safety.py`); each environment has its own kubeconfig and subprocesses never see the user's
(`tools.run`, `safety.default_kubeconfig_paths`); errors derive from `errors.KubeREPError`, exit codes 0 ok,
1 failure, 2 config, 3 prerequisite, 4 safety.

**Keep in sync**: the agent guide has three copies, `src/kuberep/agent_guide.md`,
`integrations/claude-code/skills/kuberep/SKILL.md` and `integrations/AGENTS.md`;
`tests/unit/test_agent_guide.py` fails when they differ. `tests/unit/test_agents_md.py` checks this file.

**Commits**: no absolute paths or user names in committed files; never `rm -rf`.
