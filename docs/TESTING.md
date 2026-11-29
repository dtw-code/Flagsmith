# Testing

Four gates, and they exist for different reasons.

| Gate | Command | What it is | Last measured |
| --- | --- | --- | --- |
| **Fast** | `pytest -q -m "unit or fixtures"` | Pure logic plus whole graphs driven over fixture data and fake adapters. No credentials, no network, no subprocesses. Runs on every commit. | **896 passed / 1 skipped**, ~4½ min |
| **Scenarios** | `guardian demo run all` | 14 end-to-end stories through the real graphs, each with a pass condition. | **14/14, 60/60 checks**, ~2 min |
| **Slow** | `pytest -q -m slow -n 4 --dist loadfile` | Spawns real processes and builds real git worktrees, including `kill -9` mid-write. Milestone gate only. | **134 passed**, ~10 min |
| **Chaos** | `guardian demo chaos --runs 30 --seed 1` | Random faults injected into the two paths that change things, then the invariants checked on whatever state is left. | **apply 30/30, finish 7/7** invariant-clean |

The fast gate figure is from a run on 2026-11-29. The scenario, slow and chaos figures are from the
last full milestone gate — re-measure them before quoting them anywhere that matters.

Why the split: importing the graph library costs ~2.7 s in a fresh interpreter, and the crash-safety
tests deliberately use real processes, so each spawn pays that again. The tests' own logic is ~0.02 s.
More workers don't help the slow tier either — what it contends on is process creation, which is the
very thing it does.

```powershell
.venv\Scripts\python.exe -m pytest -q -m "unit or fixtures"
```

```powershell
.venv\Scripts\python.exe -m guardian demo run all
```

Test markers (applied centrally in `tests/conftest.py`, one line per file, not a decorator per test):
`unit` (milliseconds, pure logic), `fixtures` (real graphs, fake adapters), `slow` (real processes
and git), `sandbox` and `live` (need credentials, and **skip cleanly** when they're absent).

One caveat worth knowing: `tests/fixtures/test_scenarios.py` alone does **not** cover S1–S14 — it
parametrises six of them. The full lock is `guardian demo run all`.

---

## The 14 scenarios

Each one builds a private fake world in `.guardian/demo/<scenario>/`: a fresh database, a fake flag
store, a throwaway git repository and a local bare repo standing in for GitHub. The real services are
unreachable while it runs. Add `--interactive` to any single scenario and you become the approver.

| Id | Scenario | What it proves |
| --- | --- | --- |
| S1 | `higher_better_win` | A winner is found, a human is asked, **nothing changes before approval**, then everyone gets it and it's verified |
| S2 | `two_winners` | The person must choose; the choice is bound into the approval |
| S3 | `lower_better_win` | Direction is normalised — "error rate went down" is a win |
| S4 | `critical_rollback` | Critical metric, very bad variant: alert first, then everyone moved to control after approval |
| S5 | `harm_noncritical` | Harm on a non-critical metric: a proposal, no alert |
| S6 | `systemic_failure` | Notify only, never a proposal |
| S7 | `no_proposal_cases` | Seven situations that must **not** produce a proposal, each with its reason and numbers |
| S8 | `rejections` | Rejecting at A1, A2 or A3 changes nothing |
| S9 | `stale_evidence` | Evidence that moved supersedes the proposal, or voids the approval |
| S10 | `cleanup_then_pr` | Redundant flag found, worktree edited, lint/build/tests green against baseline, diff shown, PR **only** after approval, decoy flags untouched |
| S11 | `red_tests` | Red tests: no PR is offered, the worktree is kept for you to look at |
| S12 | `flag_deletion` | Refuses until you've merged; needs a typed `DELETE <flag>`; confirmed by re-listing features |
| S13 | `crash_safety` | `kill -9` through the real command line, then resume: one approval, one write |
| S14 | `audit` | One story from evidence to deletion; tampering is detected |

```powershell
.venv\Scripts\python.exe -m guardian demo run S4 --interactive
```

---

## Chaos

```powershell
.venv\Scripts\python.exe -m guardian demo chaos --runs 30 --seed 1
```

`--path apply|finish|all` picks a path. The same seed replays the same faults.

**The faults:** a failing call; a response lost *after* the call took effect; a call that answers OK
and does nothing; the process dying before or after a write; a kill switch tripping between steps; a
probe that lies; an approval that expires before the retry.

**On the apply path** (A1, where traffic moves) eight invariants must hold:

1. No write without an earlier approval
2. No write took effect twice
3. Never stuck half-way once resumed
4. `VERIFIED` is true against an independent probe
5. A non-verified proposal is never silent
6. Only the Development environment ever appears in the action log
7. Exactly one approval row
8. The audit chain verifies, with no secret in any database file

**On the finish path** (A4, the only irreversible call) seven more: the flag is never deleted without
an A4 approval recorded first; the delete took effect at most once; the database and the project agree
on whether the flag exists; the flag is never deleted while the pull request is unmerged; exactly one
A4 approval row; a run that did **not** delete always says why; plus the same audit and secret checks.

The table it prints has two state columns on purpose — **where the fault left things**, and **after a
resume**. The first is the one that matters. A lying probe and a tripped kill switch both stop at
`PARTIAL` rather than claiming success, and only a person re-running the command moves them on. A
silent no-op and an expired approval *stay* `PARTIAL`, because neither can be fixed without a human.

This isn't decoration. The finish-path invariants were added late, and the first full run found a real
bug on its first pass: a delete whose response was lost had really happened, but the proposal was left
at `PR_MERGED` for good, because a retry would delete nothing and fail again.

---

## Running against real credentials

`sandbox`- and `live`-marked tests skip cleanly with no credentials, so the fast gate is safe to run
anywhere. With credentials configured they exercise throwaway `guardian_demo_*` flags in Development
only — `guardian sandbox seed`, `status`, `teardown` manage them.
