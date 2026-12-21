# Inner-loop benchmark: repeats and a stronger model (2026-12-21)

Five runs of the same four sessions (without/with KubeREP, session 1 punctuation, session 2 shout):
three with Haiku 5.5 (run 1 is [the first run](2026-12-21-haiku.md)) and two with Sonnet 5.5. Same
setup as the first run: fresh subagents, one session at a time, macOS arm64, Colima, kind node image
and Python base image already cached. Each run started from fresh repositories and kubeconfigs, and
its clusters were deleted afterwards.

All 20 sessions did the task. After each run I applied three Greetings in both arms: `punctuation: "?"`
gave "Hello, Reader?", no punctuation "Hello, Reader!", `shout: true` "HELLO, READER!".

## Per session: median (min-max)

| model, session | wall s | tokens in (k) | output | turns | failed calls | waiting on env s |
|---|---|---|---|---|---|---|
| Haiku, without 1 | 250 (99-272) | 775 (757-995) | 7,381 | 12 (12-15) | 1, 1, 1 | 182 (45-198) |
| Haiku, with 1 | 125 (117-130) | 882 (795-1,383) | 8,427 | 13 (12-19) | 2, 3, 2 | 57 (30-62) |
| Haiku, without 2 | 63 (59-71) | 592 (559-642) | 6,083 | 9 (9-10) | 0, 1, 0 | 19 (5-20) |
| Haiku, with 2 | 100 (90-100) | 745 (734-1,031) | 8,842 | 11 (11-15) | 2, 0, 2 | 32 (28-39) |
| Sonnet, without 1 | 60, 66 | 336, 385 | 2,632 | 6, 7 | 0, 1 | 18, 9 |
| Sonnet, with 1 | 90, 88 | 414, 400 | 3,260 | 7, 7 | 0, 0 | 24, 23 |
| Sonnet, without 2 | 35, 173 | 275, 463 | 3,224 | 5, 8 | 0, 0 | 6, 6 |
| Sonnet, with 2 | 52, 59 | 286, 483 | 3,260 | 5, 8 | 0, 1 | 7, 16 |

Sonnet cells list both runs. Final context was 69k-83k for Haiku and 59k-66k for Sonnet in every
session. The KubeREP arm ended 3k-5k higher (CLAUDE.md, the component file, test output).

## Per run, both sessions together

| run | without: wall, tokens in | with: wall, tokens in | tokens in, with vs without |
|---|---|---|---|
| Haiku 1 | 314 s, 1.37M | 217 s, 1.53M | +12% |
| Haiku 2 | 170 s, 1.40M | 220 s, 2.13M | +52% |
| Haiku 3 | 331 s, 1.55M | 225 s, 1.91M | +23% |
| Sonnet 1 | 95 s, 0.61M | 142 s, 0.70M | +14% |
| Sonnet 2 | 238 s, 0.85M | 147 s, 0.88M | +4% |

## What happened

- **Haiku without KubeREP, session 1, every run:** `config/rbac.yaml` has no namespace, so the
  ServiceAccount landed in `default` and the rollout hung until the agent found it. Two runs re-applied
  with `-n`, one fixed the file. Run 2 found it fastest (99 s).
- **Sonnet without KubeREP** did the same work in 5-8 calls by batching: one call edits the code
  *and* creates the kind cluster, builds, loads and applies.
  Sonnet run 2's 173 s second session was a stalled `cat`, not the environment.
- **With KubeREP:** all 10 sessions (both models) read CLAUDE.md and used only `kuberep` for the
  cluster (`up`, `deploy`, `test`, `status`, `kubeconfig`; Sonnet also `verify`). None called kind or
  `docker build` directly. Every one ran the component's 9-step reconciliation test. Haiku's extra
  failures were mostly shell quoting and blocked `rm -rf`, as in run 1. Haiku run 2's first session
  used 1.38M tokens in 23 calls, including a blocked `rm -rf` and a blocked heredoc edit.

## The hypotheses

- **H1 (setup and debugging take a large share of tokens): not supported.** Tokens go to re-reading
  the context every turn, so they follow the number of turns. Environment work shows in wall time
  (Haiku without KubeREP: 182 s of 250 s waiting on the environment), not in tokens. The env/code split
  of tool text is not reliable for Sonnet: it puts an edit and `kind create cluster` in one call, and
  the classifier calls that code. So the per-call env share is left out of this report.
- **H2 (an agent uses the CLI from project instructions unprompted): supported, 10 of 10.**
- **H3 (reuse is where KubeREP saves most): not supported, 5 of 5.** A kind cluster left running is
  reused just as easily without KubeREP. KubeREP's second session was slower in 4 of 5 runs, because it
  ran the full test again.

## Conclusions

- **Tokens:** the KubeREP arm used more input tokens in all five runs (+4% to +52%, median +14%).
  The cost is reading the instructions and component file, and running the declared test. On a
  repository this small, KubeREP does not save tokens.
- **Time:** for the weaker model's first session it halved wall time (median 125 s against 250 s), by
  avoiding the RBAC detour and rollout waits. For Sonnet it did not: Sonnet set up kind just as fast
  by hand (60-66 s against 88-90 s).
- **Model size matters more than the tool:** Sonnet used about half of Haiku's tokens and turns in
  both arms. Haiku, the "small model" case, works fine with KubeREP. It needed no help beyond the
  60-line guide, and every with-session passed.
- **What KubeREP reliably adds is verification depth**, not savings: every KubeREP session ran the
  project's reconciliation test (restart recovery, invalid spec). No session without it did.

## Limits

- Two or three runs per cell; the spread (Haiku session 1: 99-272 s) is as large as most differences.
- One small operator whose image builds offline from a cached base image. Fresh image pulls, a bigger
  repository or a multi-component stack were not measured, and are where setup costs more.
- Subagents, not full Claude Code sessions; the preamble tells them to read CLAUDE.md.
- The preambles were saved next to the arm repositories, and some agents listed or read the parent
  folder (one Sonnet agent read its own preamble). The text was the one it had been given, so nothing
  leaked between arms, but later runs should keep the preambles outside the run folder.
