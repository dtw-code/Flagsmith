# Experiment Guardian

Watches running Flagsmith experiments, decides what their results mean, asks a human, and then
acts: roll out a winner, move users to the safe variation when a variant is bad, clean the dead flag
out of the code, raise a pull request, and finally delete the flag. **Every step that changes
something needs a human approval, and the agent can never merge.**

```
monitor (reads, decides, proposes)  ->  review (A1: rollout or rollback)  ->  cleanup (A2: working copy, A3: PR)  ->  you merge  ->  finish (A4: delete the flag)
```

**Build state: I12 of I0–I12 — complete.** This repository integrates two finished sub-projects
— the Phase 2b decision slice (graphs, store, safety machinery) and Mini-Graph 1 (the live
Flagsmith read path) — and then ran the whole loop once against real infrastructure.
**[PROGRESS.md](PROGRESS.md) is the resume point**: status board, how to run, and the facts worth
not re-deriving. Anything listed as not built is never shown as working.

## It has actually been run, once, for real
Not a demo of a demo. On a real Flagsmith project and a real GitHub repository:

| | |
| --- | --- |
| **The experiment really ended** | Experiment 661 `payment_failure_guard`, a harmful variant, ended live at 17:24:42Z via `POST /environments/{key}/experiments/{id}/complete/`. 20 of 20 probed identities were then served `control` |
| **The cleanup diff was written by a model and policed by code** | `app.py` +7 − 89, the dead branch and the flag read gone, the conversion tracking kept, lint and build green |
| **A real pull request** | [dtw-code/Flagsmith_dummy#1](https://github.com/dtw-code/Flagsmith_dummy/pull/1), opened only after the A3 approval, head verified against GitHub, **merged by a person** — this code has no merge call |
| **The flag was really deleted** | After the merge, `payment_failure_guard` (305596) was deleted with its evaluation data, behind a typed `DELETE payment_failure_guard`, and confirmed absent by listing the project's features |

Running it for real is what found most of the bugs worth finding: ten of them across I9 and I10,
each recorded in [DECISIONS.md](DECISIONS.md). `checkpoints/I8.md`, `I9.md` and `I10.md` are the
reports.

## Rules that never bend
1. No Flagsmith write, push or PR without an approval token bound to the exact plan and evidence a person saw. The agent has no merge call and never deletes a flag by itself.
2. Default `GUARDIAN_MODE=dry_run`, which has no write backend at all — not a disabled one, none. `live` reaches the real Management API, and even then only the Development environment 119158: Production (119157) is refused by the gateway if **any** step of a plan names it, by id and by name marker.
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

Then run the wizard, which prompts for each credential, **checks it with a real call**, and stores
it without ever asking you to paste a key into a chat:

```powershell
.venv\Scripts\python.exe -m guardian setup
```

Every step is skippable and skipping one disables only its own feature. **It asks for credentials and the
configuration needed to use them, and stops** — it does not walk your experiments asking about metrics, which
is `--only metrics` if you want the draft (`D-L-08`). Nothing is pre-filled from another machine: where an
answer has a shape worth seeing, the prompt shows an example rather than a default. `--only flagsmith|github|github-login|llm|metrics|slack|approval`
re-runs a single step, `--check` lists which secrets are present by name, and `--rotate NAME` replaces
one. For the fake world you need nothing but `APPROVAL_HMAC_SECRET` — and even the `demo` profile still
offers Slack notices and the web login, because both work against the fake world. Check the result:

```powershell
.venv\Scripts\python.exe -m guardian doctor --fixtures
```

### One more step, if a real repository is the cleanup target
**A cleanup is judged by running that repository's own tests before and after the edits.** A
repository with no tests cannot be judged, and `guardian cleanup` refuses it outright rather than
letting a model edit code nothing can check (`no_test_command` / `no_tests`, `D-I12-05`).

So **before** pointing this tool at a repository, run the prompt in
**[docs/TEST_READINESS_PROMPT.md](docs/TEST_READINESS_PROMPT.md)** on it **once**, with any coding
agent, and merge the suite it produces. It is a one-off per repository, not per cleanup. That
document also states what readiness does and does not prove — worth reading before trusting it.

### One command, and it turns on what you configured
`guardian run` is meant to be the only thing you type. It reads `guardian.yaml` and `.env` and starts
everything they describe:

| Configured | What `guardian run` does with it |
| --- | --- |
| nothing | Fixture world, localhost UI, answers recorded as `local-operator` |
| `slack.enabled` + `SLACK_BOT_TOKEN` | Posts a notice when a gate opens; startup prints `notices ready: ...` |
| the three `GITHUB_OAUTH_*` / session values | **GitHub login is on, with no flag** — only owners and admins of the configured repository may approve |
| `GITHUB_MODE=real` + `GITHUB_TOKEN` | A3 pushes a branch and opens a real pull request |

Add `--live` to read real Flagsmith instead of fixtures. Login turning itself on is deliberate and
one-directional: it only ever *narrows* who may approve, so it is safe to do silently, while
`--auth github` still demands it and refuses to start if it cannot work. `--no-auth` is the way back
to the local-operator UI. Startup prints one line each for the mode, the login and the notifier, so
a wrong token shows up there rather than as silence hours later.

## Three docs, three jobs
| | |
| --- | --- |
| **[docs/RUNBOOK.md](docs/RUNBOOK.md)** | How to run it. Path A the fake world, Path B the live path with its irreversible steps marked, and a table of what each failure message means |
| **[docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)** | How it is built and where to change it. Layers, the gateway choke point, the decision ladder, durability, known gaps |
| **[docs/TEST_READINESS_PROMPT.md](docs/TEST_READINESS_PROMPT.md)** | Before pointing a cleanup at a repository: what readiness is checked, the prompt to hand an agent to write the missing tests, and what the PR tells a code owner |
| **[PROGRESS.md](PROGRESS.md)** | The resume point for a new session, and the facts worth not re-deriving |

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

**Chaos:** random faults thrown at the two paths that change things, then the invariants checked on
whatever state was left. The same seed replays the same faults.

```powershell
.venv\Scripts\python.exe -m guardian demo chaos --runs 30 --seed 1
```

The faults are: a failing call, a response lost *after* the call took effect, a call that answers ok
and does nothing, the process dying before or after a write, a kill switch between steps, a probe
that lies, and an approval that expires before the retry. On the **apply path** (A1, where traffic
moves) eight invariants hold: no write without an earlier approval, no write took effect twice,
never stuck half way once resumed, VERIFIED is true against an independent probe, a non-verified
proposal is never silent, only Development ever appears in the action log, exactly one approval row,
and the audit chain verifies with no secret in any database file. On the **finish path**
(A4, the only irreversible call) seven more: the flag is never deleted without an A4 approval
recorded first, the delete took effect at most once, the database and the project agree on whether
the flag exists, the flag is never deleted while the pull request is unmerged, exactly one A4
approval row, a run that did not delete always says why, and the same audit and secret checks.
`--path apply|finish|all` picks a path.

The table it prints has two state columns on purpose: **where the fault left things** and **after a
resume**. The first is the one that matters — a lying probe and a kill switch both stop at `PARTIAL`
rather than claiming success, and only a person re-running the command moves them on. A silent
no-op and an expired approval stay `PARTIAL`, because neither can be fixed without a human.

This is not decoration. The finish-path invariants were added at I12 and the first full run found a
real bug on its first pass: a delete whose response was lost had really happened, but the proposal
was left at `PR_MERGED` for good, since a retry would delete nothing and fail again (`D-I12-01`).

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

Any of `review`, `cleanup` and `finish` takes **`--web`** instead, which serves the same approval on
`http://127.0.0.1:8765/` and blocks exactly where the terminal prompt would. The page is rendered by
this process and nothing that *binds* a decision comes back from the browser: the evidence hash and
the plan hash are not form fields at all, so a forged or stale post has nothing to say with
(`D-I11-02`). It is localhost-only and has no authentication beyond a CSRF token, which is right for
one operator on one machine and wrong for anything shared.

In order: one monitoring cycle over the dummy experiments; open proposals, HIGH first; A1 (read it,
approve by typing END and the experiment id, then it is applied and verified); A2 then A3 (working
copy, edits, checks, then the exact diff); fake mode only, standing in for **you** merging the PR;
A4 (type DELETE and the flag name; the flag is deleted and confirmed); the audit hash chain; back to
the starting state.

`verdicts --live` runs the same ladder over experiments read from Flagsmith now, and
`--detail` adds the per-metric numbers behind each verdict - the thresholds, the Wilson
bounds and the ceiling each rate was compared against. That detail view is the artefact the
thresholds were approved against at I5, and the standard it sets still holds: a threshold nobody
can point at in that output is a threshold nobody has approved. Without `--live` both commands read
the recorded fixtures.

Other commands: `verdicts` and `verdicts-detail` (the decision table over every fixture),
`flags stale --repo <path>` (read-only: rolled-out flags still referenced in code),
`audit show --proposal <id>`, `audit show --experiment <id>` (why a case produced no proposal),
`fixtures advance` (next step of a timeline), `doctor`, `sandbox seed|status|teardown`.

## What is fake and what is real
| Piece | Default (fake) | Real option |
| --- | --- | --- |
| Experiment results | `fixtures/dummy/*.json`, same shapes as the recorded real payloads in `fixtures/real/` | `RESULTS_SOURCE=mcp`: the live MCP read path, used in anger since I3 |
| Ending the experiment | simulated (the dummy experiments do not exist in Flagsmith), labelled SIMULATED | real since I8: the Management API `complete/` route, which ends the experiment **and** redirects traffic in one irreversible call |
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

Run the slow tier as `-m slow -n 4 --dist loadfile`: more workers do not help, because what these
tests contend on is process creation, which is the very thing they do (`D-I2-09`).

Measured on this machine: the fast gate **540 passed / 1 skipped** in about 1½ minutes,
`demo run all` **14/14 scenarios, 60 checks** in about 2 minutes, and the slow tier **134 passed**
in 10 to 14 minutes — it kills real processes at node boundaries and builds a real `git` worktree
per cleanup test. Note that `tests/fixtures/test_scenarios.py` alone does **not** cover S1–S14: it
parametrises six of them, so the full lock is `guardian demo run all` (`D-I1-05`).

## Known limits
Said plainly, because a limit nobody wrote down is a limit somebody will meet.

- **Slack can tell you a gate is open; it can never answer one.** Notices are one way, by design:
  there is no inbound route, so "nothing is ever auto-approved" holds by construction rather than by
  a check. Approving *from* Slack stays dropped, for the reason `Q7` gave at I0 — a callback needs a
  public HTTPS endpoint, which is a deployment problem rather than a code one (`D-K-01`).
  Off by default; `guardian setup` offers it (in every profile, demo included) and `--only slack`
  re-runs just that step. Once it is configured, `guardian run` picks it up with no flag. It has posted to a real channel: an ask, a threaded reminder
  and a threaded withdrawal by hand, and then eight notices from a real `Runner.tick` on the fake
  world. What has *not* been done is a notice raised by `guardian run` against live Flagsmith, which
  is the same live-mode smoke still open for the web UI.
- **The web channel has a login, but it has never met github.com.** Without it the UI is localhost only
  and answers are recorded as `local-operator`; with it, only owners and admins of the configured
  repository may approve, and a non-local `--host` is refused outright unless it is on. The OAuth flow
  is exercised against a fake GitHub API only (`D-J-11`), so the first real login is still untested.
- **Only the Python cleanup pack exists.** The Dart pack named in the original plan was dropped at
  I0, because the demo app is Python and Streamlit (`V3`).
- **A cleanup can turn passing tests into skipped ones and still read green** (`D-I9-16`). The real
  run went from 12 passing to 2 passing and 8 skipped; `cleanup.compare` only looks for new failures
  and for "no tests at all", so coverage loss is invisible to it. It is stated in the pull request
  body, and it blocks nothing. Open, and deliberately so: the decision is the operator's.
- **Metric 381's ceiling (0.60) is demo-calibrated** (`D-I5-02`). A realistic 0.02 makes CONTROL
  itself breach, which is the correct verdict for that data and makes the demo show nothing. Put it
  back before any real payment traffic.
- **`min_runtime_hours: 0` and `allow_unknown_srm: true`** are demo settings. The second is not a
  choice: `srm_p_value` is null on every experiment this Flagsmith instance returns, so the strict
  setting would make the whole project DATA_UNTRUSTED.
- **A failed first step of a rollout fails the proposal** (nothing changed); the monitor proposes
  again and a new approval is needed. That is deliberate — a half-applied plan is never silently
  continued.
- **The flag the live demo used is gone**, deleted at I10. Reproducing the live path end to end
  needs a new experiment created in the Flagsmith UI on a fresh `guardian_demo_*` flag, with a
  `primary_metric_map` entry, or it can never reach WINNER. See `docs/RUNBOOK.md`.
- **One environment, one project.** Everything is scoped to Development 119158 of project 55611.
