# Cold start for contributors: onboarding and extension cost, before/after (2026-12-21)

How much does it cost a coding agent that has never seen KubeREP to (a) find out how to work on it
and (b) extend it? Measured before and after adding a root `AGENTS.md` (+ `CLAUDE.md`), a
`Makefile` that CI also runs, and the fix that makes plain `pytest -q` collect.

## Method

- Each run is a fresh general-purpose subagent (Claude Opus) with no context, one at a time.
  Before = commit 0bed5f4; after = the commit before the `docs/extending.md` collector fix.
- **Onboarding brief:** say what KubeREP is; find and run the install, test, lint and type-check
  commands (no clusters); name the CLI entry point and the main subcommands; report the files read,
  the setup-only calls and the dead ends.
- **Extension brief:** "Add a new collector plugin named `pod-restarts` that records container
  restart counts per pod. Follow the project's own extension docs. Add a unit test. Make the unit
  tests and lint pass." Run in a separate git worktree, then discarded. The after run's prompt also
  names that worktree's directory. The first after attempt got a worktree from the remote branch,
  so it saw the old tree; it is counted as a second *before* run.
- Tokens, tool calls and time come from the agent's completion record. Turns and cumulative input
  tokens come from `benchmarks/inner-loop/analyze.py` run on the transcript. Setup-only calls and
  dead ends come from each agent's own report.
- One run per arm (two for extension before). The numbers are noisy.

## Results

| brief | run | tokens | tool calls | time | turns | cumulative input | setup-only calls | dead ends |
|---|---|---:|---:|---:|---:|---:|---:|---|
| onboarding | before | 67.6k | 12 | 119 s | 11 | 648k | 8 | `pytest -q` fails at collection; `--import-mode=importlib` retry fails; no root contributor doc, commands only in CI |
| onboarding | after | 58.3k | 4 | 72 s | 5 | 267k | ~2.5 | `make dev` failed on an existing `.venv` (fixed afterwards) |
| extension | before #1 | 74.9k | 8 | 94 s | 9 | 583k | ~2.5 | none (sidestepped the break by running `tests/unit` only) |
| extension | before #2 | 79.9k | 18 | 156 s | 18 | 1,247k | 8 | in-tree collector registration not documented; collector stop vs cleanup order not documented; `pytest -q` collection break (3 calls) |
| extension | after | 66.1k | 11 | 89 s | 10 | 585k | 3 | none |

## Reading

- **Onboarding is cheaper:** 3x fewer tool calls, 40% less time, and 59% less cumulative input.
  It read 4 files (`AGENTS.md`, `Makefile`, `pyproject.toml`, a grep of `cli.py`) where the
  baseline read the README and reverse-engineered the CI workflow.
- **Extension: smaller and less certain.** The after run used fewer tokens and less time than
  either before run, and its setup calls were in the same range as the better before run. The
  two before runs differ by 2x in calls and cumulative input, so this spread is bigger than the
  after/before difference. What did change: the after agent read `AGENTS.md` first, went to the
  right doc section and file, and hit no dead ends. Before #2 lost 3 calls to the test break and
  had to work out the undocumented in-tree registration.
- The dead ends from before #2 (where a built-in collector goes, that `stop` runs before cleanup)
  were fixed in `docs/extending.md` after the after run, so they are not in these numbers.
