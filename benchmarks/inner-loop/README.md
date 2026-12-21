# Inner-loop benchmark: does KubeREP save an agent's tokens?

KubeREP's direction rests on three hypotheses. This benchmark tests them on the task a developer
actually gives an agent: change a controller and check the change in a cluster.

- **H1.** Setting up and debugging the environment takes a large share of the tokens of a typical
  Kubernetes development session.
- **H2.** An agent uses a CLI it learned about from the project's instructions (CLAUDE.md, AGENTS.md
  or a skill) without being told to in the task.
- **H3.** Reusing an environment (the second task of the day) is where KubeREP saves the most.

## Design

The sample repository is `examples/operator`: a ~270-line controller (Python standard library only)
that turns a `Greeting` custom resource into a ConfigMap. Its image builds without network access.

Two arms, each a fresh git repository made by `setup.py`:

| arm | repository | tools on PATH |
|---|---|---|
| `without` | controller, Dockerfile, `config/` manifests, a sample, a neutral README | docker, kind, kubectl |
| `with` | the same, plus `kuberep-component.yaml`, its reconciliation test, and the agent guide as `CLAUDE.md` | the same, plus `kuberep` |

Both arms get the same two tasks, in two separate agent sessions on the same repository:

1. `prompts/session1.md`: add `spec.punctuation` and verify it in a real local cluster; keep the
   cluster running.
2. `prompts/session2.md` (a fresh session, later the same day): add `spec.shout` and verify it.

The task prompts never mention KubeREP (H2). The preamble (`prompts/preamble.md`) only says what any
coding agent knows: the repository path, the tool PATH, and that project instructions in CLAUDE.md or
AGENTS.md apply. Each arm has its own `KUBECONFIG`, so no run touches the user's kubeconfig.

## Metrics (`analyze.py`)

Read from each session's transcript (Claude Code JSONL):

- tokens: all input processed (fresh + cache writes + cache reads), cache reads, output, and the
  final context size;
- tool calls and failed tool calls, split into `env` (shell commands that run kind, kubectl,
  kuberep, docker, helm, kwokctl or colima) and `code` (reading, searching and editing files, and
  other commands). Agents batch steps into one call; a call whose first step reads or inspects files
  (`cat`, `ls`, `git`, ...) counts as `code`, after dropping the session's `export ...; cd ...`
  prefix;
- the environment share: the `env` part of all tool input and output text, by characters. Tool text
  is what fills the context, so this approximates the share of context tokens spent on the
  environment (H1);
- wall time, and the time spent waiting for `env` commands.

`python benchmarks/inner-loop/analyze.py T1.jsonl [T2.jsonl ...] [--json]` prints one row per
transcript and a total.

## Running it

```bash
python benchmarks/inner-loop/setup.py --arm without --out RUNDIR/without
python benchmarks/inner-loop/setup.py --arm with --out RUNDIR/with
```

`setup.py` prints the preamble for its arm. Start a fresh agent session per task, with the preamble
followed by the task prompt, and keep each session's transcript. With a signed-in Claude Code CLI:

```bash
claude -p --model MODEL --output-format stream-json --verbose "$(cat preamble.txt session1.md)" > s1.jsonl
```

Afterwards, delete the clusters the sessions left behind (`kind get clusters`, `kuberep status --all`).

Options and variants:
- `--arm adopt` is the `with` arm without `kuberep-component.yaml` and the test: a project that has
  not adopted KubeREP yet.
- `--ca-file PEM` (behind a TLS-intercepting proxy): every arm's preamble names the CA file in the
  same words and exports `KUBEREP_EXTRA_CA_FILE`. Keep the file in a folder of its own, outside
  `~/.kuberep`. Agents list the folder a path points to, and KubeREP's caches must not be visible to
  the `without` arm.
- Tasks: `prompts/session1.md` and `prompts/session2.md` (operator: punctuation, then shout), and
  `prompts/kueue/session1.md` (Jobs admitted by Kueue; needs a cluster with Kueue v0.21.0).
- Run `setup.py` with a Python whose directory does not hold `kuberep` (`uv run` is fine: setup skips
  such directories when it builds PATH).

## Limits

- One run per arm and session is an anecdote, not a distribution. Repeat runs before drawing firm
  conclusions.
- The `with` arm's repository already contains `kuberep-component.yaml`: it measures a project that
  has adopted KubeREP, not the cost of adopting it.
- The `env`/`code` split is a command-name heuristic. It breaks for agents that put an edit and
  cluster commands in one call (Sonnet does): those calls count as code. Compare wall time and total tokens instead.
- Keep the printed preambles outside the run folder: agents list the parent folder and may read them.
