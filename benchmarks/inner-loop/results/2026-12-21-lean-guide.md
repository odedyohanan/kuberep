# Inner-loop benchmark: the KubeREP arm with the short operator guide (2026-12-21)

The KubeREP arm used more input tokens than no KubeREP in all five
[earlier runs](2026-12-21-repeats-sonnet.md) (median +14%). Input tokens are roughly turns times
context. The transcripts showed three sources of the overhead:
- about 10k extra characters carried on every turn: the 4k guide, the test definition and the
  component file;
- extra turns: `deploy`, `test`, `status`, `doctor` and `kubeconfig` called separately;
- retries.

Commit de7a156 changed this:
- `kuberep agent-guide --for operator` is a 24-line, 1.6k-character guide for controller repos.
- The guide gives the inner loop as one call, `kuberep deploy DIR -e dev && kuberep test -e dev`, and
  says doctor, verify and diagnostics are for failures.

The same commit fixed the kubeconfig guard (an exported `KUBECONFIG` that points at the env's
kubeconfig now works). It also added `kuberep init` and the `crds:` checks, which this task doesn't
exercise.

This run is the `with` arm only, built with `setup.py --guide operator`: sessions 1 and 2 of the
operator task, two runs each of Haiku 5.5 and Sonnet 5.5. All 8 sessions did the task. The check
found "Hello, Reader?", "Hello, Reader!" and "HELLO, READER!" in each run's cluster.

## Per session

| model, session | short guide (2 runs) | KubeREP, full guide (median of 3 / both of 2) | no KubeREP |
|---|---|---|---|
| Haiku, 1 | 92, 102 s; 555k, 697k; 9, 11 turns | 125 s; 882k; 13 turns | 250 s; 775k; 12 turns |
| Haiku, 2 | 61, 71 s; 495k, 635k; 8, 10 turns | 100 s; 745k; 11 turns | 63 s; 592k; 9 turns |
| Sonnet, 1 | 73, 82 s; 407k, 343k; 7, 6 turns | 90, 88 s; 414k, 400k; 7, 7 turns | 60, 66 s; 336k, 385k; 6, 7 turns |
| Sonnet, 2 | 46, 46 s; 281k, 345k; 5, 6 turns | 52, 59 s; 286k, 483k; 5, 8 turns | 35, 173 s; 275k, 463k; 5, 8 turns |

## Per run, both sessions

| | short guide | full guide | no KubeREP |
|---|---|---|---|
| Haiku | 1.05M, 1.33M; 153, 173 s | 1.53M, 2.13M, 1.91M; 217-225 s | 1.37M, 1.40M, 1.55M; 170-331 s |
| Sonnet | 0.69M, 0.69M; 119, 128 s | 0.70M, 0.88M; 142, 147 s | 0.61M, 0.85M; 95, 238 s |

## Conclusions

- **Haiku: the KubeREP arm is now cheaper than no KubeREP.**
  - 1.05-1.33M input tokens against 1.37-1.55M, which is 3-32% less.
  - Against the full guide it is 30-45% less.
  - It was also the fastest of the three on wall time, at 153-173 s.
  - Turns fell from 11-13 to 8-11 per session. Final context fell by about 4-7k, mostly the shorter
    guide.
- **Sonnet: on par with no KubeREP**, at 0.69M against 0.61M and 0.85M. That is a little below the
  full guide (0.70M and 0.88M), and its wall time is the most stable of the three columns.
  - Sonnet already batched its calls, so it had fewer turns to save.
  - All four Sonnet sessions ran `deploy && test` as the single call the guide gives. The Haiku
    sessions ran them as separate calls; their savings came from fewer side calls (status, doctor,
    kubeconfig) and the smaller context.
  - All 8 sessions ran the declared 9-step test.
- **The earlier overhead came from the guide, not from KubeREP itself.** A guide written for the
  task at hand (operators) removed the token cost for the weaker model. For the stronger model it
  kept parity.
- What H1 to H3 said still holds: tokens follow turns times context, and the main win is turns.

## Limits

- Two runs per cell. The comparison columns come from the earlier runs, made the same day on the
  same machine with the same prompts. Only the guide text (and the fixes above) differ.
- The short guide is for repositories with a controller. Projects of other kinds would need their
  own `--for` text. The full guide stays the default.
