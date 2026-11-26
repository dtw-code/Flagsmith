# Experiment Guardian

Watches running Flagsmith experiments, decides what their results mean, asks a human, and then
acts: roll out a winner, move users to the safe variation when a variant is bad, clean the dead flag
out of the code, raise a pull request, and finally delete the flag. **Every step that changes
something needs a human approval, and the agent can never merge.**

```
monitor (reads, decides, proposes)  ->  review (A1: rollout or rollback)  ->  cleanup (A2: working copy, A3: PR)  ->  you merge  ->  finish (A4: delete the flag)
```

**Build state: I1 of I0–I12.** This repository integrates two finished sub-projects — the Phase 2b
decision slice (graphs, store, safety machinery) and Mini-Graph 1 (the live Flagsmith read path).
**[PROGRESS.md](PROGRESS.md) is the resume point**: status board, how to run, and the facts worth
not re-deriving. Results still come from fixtures; the live read path arrives in I3 and
`guardian setup` in I2. Anything listed as not built is never shown as working.

## Rules that never bend
1. No Flagsmith write, push or PR without an approval token bound to the exact plan and evidence a person saw. The agent has no merge call and never deletes a flag by itself.
2. Default `GUARDIAN_MODE=dry_run`. `live` currently means a **fake** flag world, or the **sandbox** (throwaway `guardian_demo_*` flags in the Development environment 119158 only). Production (119157) is refused by the gateway if any plan step names it.
3. Verdicts come from `stats.py`, never from a model. The model only words messages and proposes cleanup edits, which plain code then accepts or refuses.
4. Anything not verified against the real service is marked `UNVERIFIED` and takes the no-action branch.
5. No secret in graph state, the database, logs, prompts, commits or PR text.
6. Order: shift traffic, clean the code, merge and deploy, delete the flag last.

## Set up (Windows PowerShell, from the project folder)
```powershell
python -m venv .venv
```

```powershell
.venv\Scripts\python.exe -m pip install -r requirements.txt
```

```powershell
copy .env.example .env
```

Edit `.env`: set `APPROVAL_HMAC_SECRET` to any random string of 16 characters or more. That is all
the fake world needs. The other keys are only for the sandbox and real GitHub (below). From I2 this
is replaced by `guardian setup`, which prompts for each value, checks it with a real call and never
asks you to paste a key into a chat. Check the setup:

```powershell
.venv\Scripts\python.exe -m guardian doctor --fixtures
```

## Prove it works: the scenarios
`guardian demo run` builds a private fake world for each scenario in `.guardian/demo/<scenario>/` (fresh database, fake flag store, a throwaway git repo, a local bare repo standing in for GitHub), drives the same graphs as the real commands with scripted decisions, and checks the pass condition. Real services are unreachable during it.

```powershell
.venv\Scripts\python.exe -m guardian demo run all
```

```powershell
.venv\Scripts\python.exe -m guardian demo run list
```

```powershell
.venv\Scripts\python.exe -m guardian demo run S4 --interactive
```

| Id | Scenario | What it proves |
| --- | --- | --- |
| S1 | higher_better_win | a winner is found, a human asked, nothing changes before approval, then everyone gets it and it is verified |
| S2 | two_winners | the person must choose; the choice is bound into the approval |
| S3 | lower_better_win | direction is normalised: "error rate went down" is a win |
| S4 | critical_rollback | critical metric, very bad variant: alert first, then everyone is moved to control after approval |
| S5 | harm_noncritical | harm on a non-critical metric: a proposal, no alert |
| S6 | systemic_failure | notify only, never a proposal |
| S7 | no_proposal_cases | seven situations that must not produce a proposal, each with its reason and numbers |
| S8 | rejections | rejecting at A1, A2 or A3 changes nothing |
| S9 | stale_evidence | evidence that moved supersedes the proposal or voids the approval |
| S10 | cleanup_then_pr | redundant flag found, worktree edits, lint/build/tests green against baseline, diff shown, PR only after A3, decoys untouched |
| S11 | red_tests | red tests: no PR is offered, the worktree is kept |
| S12 | flag_deletion | refuses until you merged; typed `DELETE <flag>`; confirmed by listing features |
| S13 | crash_safety | `kill -9` through the real command line, resume: one approval, one write |
| S14 | audit | one story from evidence to deletion; tampering is detected |

**Chaos:** random faults (failing calls, lost responses, silent no-ops, the process dying, a kill switch, a lying probe, an expired approval) thrown at the apply path, then eight invariants checked: no write without an earlier approval, no write took effect twice, never stuck half way, VERIFIED is true, a non-verified proposal is never silent, only Development appears, one approval, audit chain and secrets. The same seed replays the same faults.

```powershell
.venv\Scripts\python.exe -m guardian demo chaos --runs 60 --seed 1
```

## Day to day, by hand
In the fake world nothing is real, so this is safe to explore. `guardian demo init-repo` makes the throwaway repository the cleanup works on.

```powershell
.venv\Scripts\python.exe -m guardian demo init-repo
```

```powershell
.venv\Scripts\python.exe -m guardian watch
```

```powershell
.venv\Scripts\python.exe -m guardian inbox
```

```powershell
.venv\Scripts\python.exe -m guardian review <id>
```

```powershell
.venv\Scripts\python.exe -m guardian cleanup <id>
```

```powershell
.venv\Scripts\python.exe -m guardian github fake-merge 1
```

```powershell
.venv\Scripts\python.exe -m guardian finish <id>
```

```powershell
.venv\Scripts\python.exe -m guardian audit show --proposal <id>
```

```powershell
.venv\Scripts\python.exe -m guardian audit verify
```

```powershell
.venv\Scripts\python.exe -m guardian verdicts
```

```powershell
.venv\Scripts\python.exe -m guardian verdicts --live --detail
```

```powershell
.venv\Scripts\python.exe -m guardian fixtures reset
```

In order: one monitoring cycle over the dummy experiments; open proposals, HIGH first; A1 (read it,
approve by typing END and the experiment id, then it is applied and verified); A2 then A3 (working
copy, edits, checks, then the exact diff); fake mode only, standing in for **you** merging the PR;
A4 (type DELETE and the flag name; the flag is deleted and confirmed); the audit hash chain; back to
the starting state.

`verdicts --live` runs the same ladder over experiments read from Flagsmith now, and
`--detail` adds the per-metric numbers behind each verdict - the thresholds, the Wilson
bounds and the ceiling each rate was compared against. That detail view is the artefact a
person approves at the I5 checkpoint: a threshold nobody can point at in that output is a
threshold nobody has approved. Without `--live` both commands read the recorded fixtures.

Other commands: `verdicts` and `verdicts-detail` (the decision table over every fixture),
`flags stale --repo <path>` (read-only: rolled-out flags still referenced in code),
`audit show --proposal <id>`, `audit show --experiment <id>` (why a case produced no proposal),
`fixtures advance` (next step of a timeline), `doctor`, `sandbox seed|status|teardown`.

## What is fake and what is real
| Piece | Default (fake) | Real option |
| --- | --- | --- |
| Experiment results | `fixtures/dummy/*.json`, same shapes as the recorded real payloads in `fixtures/real/` | **I3**: the live MCP read path |
| Ending the experiment | simulated (the dummy experiments do not exist in Flagsmith), labelled SIMULATED | the Management API route is verified in `SPIKE_FINDINGS.md`; wired in **I8** |
| Flag state, identity probe | `FakeFlagStore` (a model of a running experiment, drafts and publishing) | `FLAG_BACKEND=sandbox` after `guardian sandbox seed`: real throwaway flags in Development |
| git | real git, on a throwaway repo | the same |
| GitHub | a local bare repo plus a record of the `gh` command it would run | `GITHUB_MODE=real` with `GITHUB_REPO` and a fine-grained `GITHUB_TOKEN` (see `docs/phase2b/B8.md`) |
| Model for cleanup edits | scripted | `CODER=openrouter` with `LLM_MODEL_CODER`, `OPENROUTER_API_KEY` and `ALLOW_SOURCE_TO_LLM=1` |

## States and gates
`PENDING_APPROVAL` -A1-> `APPROVED` -> `SHIFTING` -> `APPLIED` -> `VERIFIED` -> `CLEANUP_OFFERED` -A2-> `CLEANUP_RUNNING` -> `PR_PENDING_APPROVAL` -A3-> `PR_RAISED` -you merge-> `PR_MERGED` -A4-> `FLAG_DELETED`. Side exits: `REJECTED`, `SUPERSEDED`, `PARTIAL` (say what is done and what is not), `FAILED`. A crash can happen anywhere: running the same command again continues, and nothing is written twice.

## Settings you will meet
`policy.yaml` holds every threshold and which metrics are critical (declared by a person, never
guessed from a name); the loader refuses unknown keys. `.env.example` lists the environment keys.
`DECISIONS.md` records every design decision and the reason, `SPIKE_FINDINGS.md` what the live
Flagsmith calls really returned, `INTEGRATION_MAP.md` where each module came from, and
`checkpoints/I*.md` the report of each integration milestone. The two sub-projects' own reports are
kept under `docs/phase2b/`.

## Tests
Two gates, because the git- and subprocess-bound tests cost minutes rather than seconds
(`D-I1-03`). The fast gate runs on every commit:

```powershell
.venv\Scripts\python.exe -m pytest -q -m "unit or fixtures"
```

Before every milestone checkpoint, the slow tier and the full scenario lock as well:

```powershell
.venv\Scripts\python.exe -m pytest -q -m slow
```

Measured on this machine: the fast gate is about 45 seconds, `demo run all` about 2 minutes, and the
slow pytest tier about 15 minutes — it kills real processes at node boundaries and runs a real
`git` worktree per cleanup test. Note that `tests/test_scenarios.py` alone does **not** cover
S1–S14: it parametrises six of them, so the full lock is `guardian demo run all` (`D-I1-05`).

## Known limits
Results come from fixtures; the live read path and `guardian report` arrive in I3, and
`guardian setup` with its credential broker in I2. The real MCP read transport, the GitHub REST
calls and the sandbox flag calls are tested against stubs shaped from recorded payloads and
documentation; the first real run of each is the proof. `gh` is not installed on this machine, so
GitHub uses a fine-grained token. A failed first step of a rollout fails the proposal (nothing
changed); the monitor then proposes again and a new approval is needed. Only the Python cleanup pack
exists. The web and Slack channels (I11) are not built.
