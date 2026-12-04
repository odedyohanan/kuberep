# Development plan (as executed)

| phase | what | who | status |
|---|---|---|---|
| 0 Environment inspection | macOS arm64, 11 CPU / 36 GB host; Colima Docker VM 8 CPU / 16 GB; kind 0.33, kwokctl 0.8.0, kubectl 1.36, helm 4.2, Python 3.11, uv; default kubeconfig holds unrelated remote clusters (never touched); an unrelated local kwok cluster exists (never touched) | A | done |
| 1 Research | dependency matrix, build-vs-reuse, licensing, compatibility, integration facts | B | done |
| 2 Architecture | contracts (config kinds, backend, component, stack, workload, scenario, metric, result), ADRs 0001-0006 | A | done |
| 3 Vertical slice | hybrid kind+KWOK env → default scheduler → seeded GPU workload → watch-based observations → artifacts → cleanup | A | done, validated |
| 4 Parallel implementation | C, D, E, F, G in worktrees; I writes acceptance tests from the spec concurrently | C-G, I | done (6 branches merged; integration conflicts resolved by A) |
| 5 Independent verification | QA acceptance round 1 on the pre-integration tree (18 defects), round 2 on the integrated tree; integration tests of every agent re-run on main | I, A | done |
| 6 Review & remediation | security/licensing (J) + senior code review (K) on the integrated tree; all critical/high/medium findings fixed, 96 honesty unit tests added (review-findings.md) | J, K, A + test subagent | done |
| 7 Final validation & report | acceptance re-run after remediation, docs verified against the code by a docs subagent, final report | A | done (final-report.md) |

Environmental blocker found in phase 3: a TLS-intercepting proxy prevented every image pull inside
the Docker VM and kind nodes. Resolution: with the user's permission the proxy CA was added to the
Docker VM trust store (local machine change, not part of the product), and KubeREP gained the opt-in
`KUBEREP_EXTRA_CA_FILE` setting that injects a CA into kind nodes (ADR 0006).
