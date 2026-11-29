# PROGRESS.md — resume point

*(Build history. Users want the [README](../../README.md) and [docs/RUNBOOK.md](../RUNBOOK.md); the rest of this folder is indexed in [docs/dev/README.md](README.md).)*

**Read this file first, and only this file, when starting a milestone.** It exists so no session
has to re-read the two sub-projects, re-run the suites or re-derive the facts below. If something
here is wrong, the code wins — fix this file in the same commit.

Last updated: **LAB1 — five live experiments, one per verdict, all five reached** · 2026-11-28

**LAB1 (the experiment lab) — built and verified live, uncommitted.** Project 56888 / Development was empty;
it now runs **five experiments, one for each rung of the ladder**, driven by the real app at
`Flagsmith_dummy_app/experiment_lab`. On the first read after ~3,060 simulated learners,
`guardian verdicts --live` returned **WINNER (1724), HARMFUL_VARIANT (1725), SYSTEMIC_FAILURE (1726),
SEVERE_HARM (1727) and INCONCLUSIVE (1728)** — no second traffic run, no threshold moved; only the traffic
is calibrated, `policy.yaml` is the shipped file. 1727's primary metric is **mean**-family
(`lesson_load_ms`, 1501 → 2384 ms), so the mean path now has a second live confirmation independent of 1542.
New: `spikes/seed_lab.py` (idempotent provisioner), `spikes/record_lab.py`, `fixtures/real/call_get_*_172[4-8].json`,
`tests/fixtures/test_lab_verdicts.py` (20 tests), six new tests in `tests/unit/test_policy_live.py`,
policy entries for metrics 1767–1772. **The app was rewritten around the five** (new `learnloop/experiments.py`,
retuned `knobs.py`, threaded `sim.py`, one test file per flag, `cleanup.yaml` pointed at its real call names,
`EXPERIMENTS.md` as the observation guide). Report: `checkpoints/LAB1.md`, rulings `D-LAB-01..06`.
Three API facts that cost time: `create_feature` silently drops `multivariate_options[].key` and a null key
means **no exposure is ever sent**; MCP `create_metric` does not declare `definition` (use the Management API
route `experiment-metrics/`); `create_experiment` attaches inline metrics but echoes `metrics: []`.
Open: no proposal was created or approved from any of the five, so nothing has been written to a flag; the
six plain flags exist only as app defaults, not in project 56888.

**N (mean/aggregate metrics) — built, uncommitted:** the calculation engine judged `occurrence` only; it now
has a second metric family (`count`/`sum`/`mean`) sharing the same ladder. New `guardian/aggregates.py`
(mean, variance from `sum_squares`, log-ratio inference, mean CI bound), policy keys
`supported_aggregations` / `allow_computed_inference` / `min_sum_mean` / `mean_z` /
`zero_baseline_tolerance` and per-metric `ceiling_unit`, fixtures `M15..M19`, tests
`tests/unit/test_aggregates.py` plus the mean block of `test_stats.py`; rulings `D-N-01..06`.
**All of it is off by default** (`supported_aggregations: [occurrence]`), so no verdict moved — fast gate 786
pass, `demo run all` 14/14.
**Verified live on experiment 1542** (metric 1613 `lesson_load_ms`, `aggregation: mean`, the sandbox had one
all along): Flagsmith DOES report a full inference for a mean metric, `sum_squares` is a real second moment,
and `guardian.aggregates` reproduces Flagsmith's own lift/probability to floating point and its interval to
1e-11 once `mean_z` is the exact 95% quantile (`D-N-07`). End to end: `guardian refresh 1542` then the ladder
read HARMFUL_VARIANT -> create_rollback_proposal on `Variant_2`; the same evidence reads DATA_UNTRUSTED under
the shipped policy. Payloads recorded in `fixtures/real/*_1542.json`, asserted by
`tests/fixtures/test_mean_live.py`. Rulings `D-N-07..08`, findings in `SPIKE_FINDINGS.md`.
**`mean` is now APPROVED in `policy.yaml`** (`D-N-09`): `supported_aggregations: [occurrence, mean]`, metric
`1613` as standard/standard, `primary_metric_map "1542": "1613"`. `allow_computed_inference` stays false -
Flagsmith reports an inference for 1613, so every number on those rows is its own. Verified through the
normal path: preflight OK, `guardian refresh 1542`, one `guardian watch --cycles 1` over live Flagsmith
(`RESULTS_SOURCE=mcp`, `GUARDIAN_MODE=dry_run`) created **`prop_8ba080439f02`, ROLLBACK, HARMFUL_VARIANT** -
the first proposal ever produced here from a mean metric. Safe state is **`Variant_1`, not control** (it is
26% faster with chance_to_win 1.0). Dry-run approval logged both plan steps `PLANNED dry_run=1`, audit chain
intact, and Flagsmith re-read afterwards is identical to the recorded `from_state`.
Open: experiment 1542 is UNTOUCHED - the proposal stands APPROVED in dry run and was never executed live;
`min_sum_mean` is still 0, so the mean volume floor is effectively off; `guardian sim` cannot generate mean
data because it sends no event `value`; no `S` scenario drives a mean metric end to end.

**M (concurrent cleanups + the live `guardian run` chain) — built, uncommitted.** Two experiments crossing A3
at the same time each branched from the SAME commit (`load_job` takes `git.head_sha` and the guardian never moves
it), so each one's baseline, diff, diff-hash and residual list described the pre-merge tree: "N tests passed" at A3
was never evidence about the two together, and after the first merge the second A3 showed a tree that no longer
existed. **It had already happened** - `.guardian/archive-20261129-053925/live.db` has quiz_timer at PR_RAISED,
pricing_layout at PR_PENDING_APPROVAL and lesson_loading at BASELINED, all three on base `86820e2799`. Locality and
`touches_other_flag` meant it was never corruption of each other's flag reads, but an unverified COMBINATION shown as
two verified changes. Now: new **`guardian/cleanup_lane.py`** - A3 is a queue per target repository (first to the gate
holds it; others get `pr_in_flight` and are never asked), a job whose base has moved is **thrown away and rebuilt** on
the new tip and re-asks A3 with fresh numbers, `commit` can commit again after that rebuild, and a PR closed without
merging stops holding the lane. For live: **`Runner._recompute`** asks Flagsmith to recompute before each cycle
(policy key `refresh_before_cycle`, default true) - without it every live experiment read `stale_results` for ever and
`guardian run --live` could **never raise its first alert**; preflight now demands the coder key and checks the target
repo. Tests `tests/unit/test_cleanup_lane.py` (13), `tests/fixtures/test_cleanup_lane_graph.py` (9, slow tier), four
in `test_runner.py`. Rulings `D-M-01..07`, report `checkpoints/M1.md`.
**It then ran live on two experiments and found the one thing it still had wrong (`D-M-08`).** The lane
serialised them correctly (quiz_timer's PR 22 s after lesson_loading reached FLAG_DELETED, one `CLEANUP_REBUILT`,
one `CLEANUP_RECOMMITTED`, 106 recomputes), but the rebuild compared `base_sha` with the **local** base branch -
and a PR is merged on GitHub, which does not move a checkout. `experiment_lab` local main stayed at `75db9d0875`
while the remote went to `cdcb7e8121`, so nothing rebuilt and PR 2 conflicted on `tests/test_flags_client.py`.
`cleanup_lane.remote_tip` now fetches the base into `refs/guardian/base-<branch>` (guardian's own namespace -
no branch of the operator's is touched and they never pull) and that is what a job is judged against;
`unrelated_base` accepts that ref too, one acceptance wider than before and no more (`D-M-09`).
Open: **PR 2 is still open and conflicted** - a PR_RAISED proposal never re-enters the cleanup graph, so the fix
prevents the next one rather than mending that one. The rest of `guardian run --live` is now proven on real
infrastructure: alert, A1, A2, A3, a merged PR and a deleted flag all happened (lesson_loading, PR 1).

**J (single command + web UI) — phases 0-3 built, uncommitted:** `guardian run` (`guardian/runner/`, `guardian/web/ui.py`),
tests `tests/unit/test_runner.py`, `tests/fixtures/test_runner_web.py`; rulings `D-J-01..08`, note `checkpoints/J0.md`.
Open: pre-cycle refresh, chaos for `run` (Phase 4), GitHub login (Phase 5), live-mode smoke.

---

## 1. Read-this-much rule

| Starting… | Read |
| --- | --- |
| Any milestone | This file, then `checkpoints/I<last>.md` (open questions + what the user answered) |
| A milestone that touches behaviour | …plus the matching section of the Integrated Build Plan, and Phase 2 for the contracts |
| A milestone that touches Flagsmith | …plus `SPIKE_FINDINGS.md`. **Never** guess a tool name or field |
| A milestone that moves code | …plus `INTEGRATION_MAP.md` §2 for that module's verb and target |
| Wondering why something is the way it is | `DECISIONS.md` — grep it before re-litigating |

Do **not** re-read the two sub-project folders wholesale. `INTEGRATION_MAP.md` already records
every file, its verb and its target.

## 1b. How much to write (user instruction, 2026-11-26)

Docs only as far as the next milestone needs to resume. `checkpoints/Ix.md` short — built, gate
numbers, blockers, open questions. `DECISIONS.md` — the ruling plus its reason in a sentence or
two. No deviation tables, no prose retelling what the diff shows. This file stays; it is the
resume point. At a human checkpoint still say plainly what is not done or not verified.

## 2. Where things are

```
C:\Users\KIIT\Desktop\AI_Proj\Flagsmith\      <- the repo (all new code goes here)
  flagsmit_phase1_dummy\    <- Mini-Graph 1, REFERENCE ONLY, git-ignored, tag pre-integration
  flagsmith_pahse2_dummy\   <- Phase 2b,     REFERENCE ONLY, git-ignored, tag pre-integration
```

Neither sub-project is ever committed or pushed (user instruction, `D-I0-01`). They are frozen at
`cc80666` (Mini-Graph 1) and `b8c89f9` (Phase 2b). Code is copied **out** of them, module by
module, with its tests; nothing in this repo imports from them at run time.

## 3. How to run

This repo has its own `.venv` on Python 3.13.0, built from the single merged `requirements.txt`.
The gates:

```powershell
.venv\Scripts\python.exe -m pytest -q -m "unit or fixtures"
```

```powershell
.venv\Scripts\python.exe -m pytest -q -m slow -n 8
```

```powershell
.venv\Scripts\python.exe -m guardian demo run all
```

### When to run which — the heavy tier is opt-in (`D-I1-14`)

| Gate | Cost | Run it |
| --- | --- | --- |
| `-m "unit or fixtures"` | ~50 s | **The default**, whenever code changed |
| one file, or `-k <expr>` | seconds | While chasing one failure — never the whole tier to diagnose one test |
| `guardian demo run all` | ~3 min | When graph/CLI **wiring** changed, and once before a checkpoint. The real S1–S14 lock |
| `-m slow -n 4 --dist loadfile` | **~16 min** | **Only before a human checkpoint**, and only if the milestone touched the cleanup / git / GitHub / finish / crash-resume paths |
| bare `pytest` | ~16 min+ | **Never** |

Three rules that cost time to learn: do not re-run the heavy tier to confirm something the fast
gate and `demo run all` already showed; **parallelism is settled at `-n 4 --dist loadfile` and buys
nothing** — the contended resource is process creation, which is the very thing those tests do, so
`-n 8` is flaky (`WinError 5` from `CreateProcess`) and the tier costs ~16 min at any worker count
(`D-I2-09`); and a tuning experiment is not verification, so do not pay for both.

- The `python` on PATH is msys and **has no pip** — always use a venv's `python.exe` (`D-M1-02`).
- `rg` is on PATH. **`gh` is not**, and is not needed: GitHub runs on a fine-grained token, configured at I10.
- **`starlette` and `uvicorn` are direct dependencies** since I11, pinned in `requirements.txt`. Both already
  arrived as `mcp`'s own dependencies, so nothing new was downloaded (`D-I11-01`).
- `dart`/`flutter` are present but unused: the demo app is Python + Streamlit (`V3`).
- Git Bash rewrites a leading `/api/...` argument — use `MSYS_NO_PATHCONV=1` (2b B1).

## 4. Status board

| I | Goal | Checkpoint | State |
| --- | --- | --- | --- |
| **I0** | Inventory and freeze both repos | **Yes** | **DONE**, Q1–Q4 answered (`D-I1-01..04`) |
| **I1** | One repo, one package, both suites green, no behaviour change | no | **DONE** |
| **I2** | Setup wizard, credential broker, merged `doctor` | **Yes** | **DONE** — setup run live by the user, sandbox profile active |
| **I3** | Live read path and `guardian report` | **Yes** | **DONE** - read live and verified against the UI by the user |
| **I4** | Live spikes on a real seeded experiment | **Yes** | **DONE** - S3 settled, S10 settled, `guardian sim` built |
| **I5** | Verdicts on live data, thresholds approved | **Yes** | **DONE** - thresholds approved, `verdicts --live` built |
| I6 | Monitor graph live, read-only soak | no | **DONE** - 7-cycle soak clean, `watch --live` |
| **I7** | Proposal graph to the gate on live evidence, dry run | **Yes** | **DONE** - replay of 661 (`D-I7-01`) |
| **I8** | Real end experiment and traffic shift in the sandbox | **Yes** | **DONE - 661 really ended live 17:24:42Z, probe 20/20 control. Rollback proven live; rollout only against a stub (`D-I8-12`)** |
| **I9** | Cleanup on the real target repo, no push | **Yes** | **DONE** - real diff on a local branch of `dtw-code/Flagsmith_dummy`, verified green, A3 not given |
| **I10** | Real PR, `guardian finish`, flag deletion | **Yes** | **DONE - PR 1 merged, flag `payment_failure_guard` really deleted 2026-11-27, confirmed absent** |
| **I11** | Web channel, optional Slack channel | no | **DONE — `--web` on review/cleanup/finish. Slack dropped at the time (`D-I11-05`), built later as one-way notices (K, `D-K-01`)** |
| **I12** | Hardening, chaos, README, demo runbook | **Yes** (final) | **DONE — finish-path chaos found `D-I12-01`; README and `docs/RUNBOOK.md` written** |

## 5. Resume point — what to do next

**Every milestone I0–I12 is done, plus J (the `guardian run` service, web UI, GitHub login), K (one-way
Slack notices) and L (setup and `guardian run` usable by someone who did not build this).** What a new
session should know, in order of how likely it is to matter:
0. **L made this clone-and-use, and found three separate bugs doing it.** `guardian setup` no longer answers
   anything on the operator's behalf: no default target repository (the old `fixtures/demo_app` default was a folder
   inside this project, which the validator rejects — and would have pointed a cleanup at the guardian itself if it
   had passed), no absolute paths in its output, no prompt when an experiment has one metric, and `allowed_environments`
   is drafted from the environment picked instead of inheriting one person's `[119158]`. The web login had **no setup
   step at all** because its three secrets were never in `SECRET_NAMES`, so `SecretStore.set` refused them by name —
   J5 shipped a login whose only route in was editing `.env` by hand. And `guardian run` now turns on what is
   configured: login comes up with no flag when the three values and a repository are there (`--no-auth` to opt out,
   `--auth github` still demands it), and startup prints a line each for mode, login and notices. The `demo` profile
   offers Slack and the login too — which is probably why a demo run "never asked about Slack". `checkpoints/L1.md`
   and `D-L-01..06` are the report.

1. **K is done and has posted to a real Slack channel.** A bot token is in `.env` and the channel id is in
   `guardian.yaml`; an ask, a threaded reminder and a threaded withdrawal went out by hand, and then eight
   notices (two alerts, six A1 asks) from a real `Runner.tick` on the fake world — so the token, the channel,
   the wording, threading and the whole join from gate to message are proved live. What is left is only a
   notice raised by `guardian run` against live Flagsmith, which is part of the live-mode smoke still open for
   the web UI. `checkpoints/K1.md`, `K2.md`, `K3.md` and `D-K-01..09` are the reports. Slack is **off by
   default** in a fresh checkout, so nothing changes for anyone else until it is turned on. The retry schedule
   (30s to 480s, six attempts, then a dead letter; permanent errors fail on the first) is written out in
   `docs/ARCHITECTURE.md` §11 under Notices — read it there rather than re-deriving it from `outbox.py`.
2. **The whole loop has run once on real infrastructure.** Experiment 661 ended live at I8, a model-written cleanup
   diff was verified at I9, [PR 1](https://github.com/dtw-code/Flagsmith_dummy/pull/1) was merged by the user at I10,
   and the flag `payment_failure_guard` was deleted and confirmed absent. `checkpoints/I8.md`, `I9.md` and `I10.md`
   are the reports.
3. **Start from `README.md` and `docs/RUNBOOK.md`**, not from this file, if the task is to run or show the system.
   The runbook has Path A (the fake world, safe and repeatable) and Path B (the live path, with the irreversible
   steps marked), plus a table of what each failure message means.
4. **One real thing is still open and it is the operator's call**: `D-I9-16`, a cleanup that turns passing tests into
   skips still reads green. It is the first thing to fix if the project continues.
5. **The live demo's flag is gone.** Any further live rollout, rollback or cleanup demo needs a NEW experiment
   created in the Flagsmith UI on a fresh `guardian_demo_*` flag, plus a `primary_metric_map` entry or it can never
   reach WINNER. 657 (the A/A noise check) is still running and untouched.

### State of the world, in one block

- Profile **sandbox**, org 41666, project **55611** (the only project in the org), environment **119158 Development**
  only. Production 119157 is never written.
- **Secrets live in `.env` at the repository root**, which is git-ignored; `use_keyring` is off in every runtime path
  and only `guardian setup --keyring` opts in (`D-I10-06`). An earlier version of this file claimed the opposite.
  Present: `FLAGSMITH_API_KEY`, `FLAGSMITH_CLIENT_ENV_KEY`, `OPENROUTER_API_KEY`, `APPROVAL_HMAC_SECRET`,
  `GITHUB_TOKEN` (fine-grained, `dtw-code/Flagsmith_dummy` only, Contents + Pull requests write).
- Gates at I12: fast gate **540 passed / 1 skipped**; `guardian demo run all` **14/14, 60/60 checks**; slow tier
  **134 passed** in 9:51; chaos **apply 30/30** and **finish 7/7** invariant-clean.
- **Three kinds of real write have now been made to Flagsmith.** Experiment 661 ended for good at I8; `guardian
  refresh` POSTs two recompute routes that change nothing served; and at I10 the flag `payment_failure_guard` was
  **deleted**, taking its experiment history and evaluation data with it. Everything else is still read-only.
- **The user's app repo** `dtw-code/Flagsmith_dummy` now has the cleanup on `main` (`fe0df09`). `origin/main` held
  only `4a32458 "first commit"` before I10: the base was seeded by pushing `72ca86d`, and local `main`, which had
  already been fast-forwarded onto the cleanup commit, was reset back to it — so the PR showed exactly the cleanup
  commit. Branch `guardian/cleanup-payment-failure-guard-3f53ee` and its worktree still exist locally and on the
  remote. That repo tracks `__pycache__`, which is why a `.pyc` appears in PR 1 (`D-I10-03`).
- Live experiments now:

  | id | feature | state |
  | --- | --- | --- |
  | 661 | payment_failure_guard | **completed** at I8, **flag deleted** at I10. Gone; the monitor skips it |
  | 657 | parity_check | running, A/A noise check, primary metric 643. Untouched |
  | 410 | payment_button_copy | status `created`, null results -> DATA_UNTRUSTED |
  | 494, 495, 496, 654 | - | DATA_UNTRUSTED until `guardian refresh` is run for them |

  Any live experiment reads DATA_UNTRUSTED on `stale_results` until it is refreshed — that is
  correct behaviour, not a bug (`D-I5-04`, `D-I8-09`).

### Four things the irreversible milestones taught, so I11+ does not re-learn them

- **State a graph needs belongs in the database, not beside it.** I9's verification artefacts were files; by I10 they
  were gone and an approved, verified commit could not be published at all (`D-I10-02`).
- **An approved step must commit only what was approved.** `git add -A` let a test run's byproducts into the commit
  (`D-I10-03`).
- **A new safety check can break a recovery path.** The A4 target check refused exactly where crash resume needed to
  reconcile; only the slow tier caught it (`D-I10-05`).
- **A test that passes because the machine lacks a credential is not a passing test** (`D-I10-06`).

### What I4 and I5 settled, so I6 does not re-open it

- **`chance_to_win` is in the metric's GOOD direction** (`D-I4-04`), pinned by test.
- **`lift` is the RAW relative change** and disagrees in sign with `chance_to_win` on every
  decrease metric (`D-I4-05`). `stats.normalise` is the only place that reconciles them.
- **A wrong semantics setting fails closed** via G5 → DATA_UNTRUSTED (`D-I4-06`).
- **Metric 381's ceiling (0.60) is demo-calibrated, deliberately** (`D-I5-02`). A realistic 0.02
  makes CONTROL breach → SYSTEMIC_FAILURE → `notify_only`, and no rollback proposal is ever
  created. Set it back before real payment traffic. The test asserts the *window*, not the number.
- **Only metric 381 is critical** (`D-I5-05`); criticality drives priority and `alert`, not the
  verdict.
- **A new experiment needs a `primary_metric_map` entry** or it can never reach WINNER, however
  good its numbers are. `tests/unit/test_policy_live.py` fails if a live experiment lacks one.
- **Segment overrides are listable**, identified by `segment_managed_by == "experiment"` (S10).
- **Event ingestion:** `POST /api/v1/events/`, `X-Environment-Key` (client-side key), body
  `{"events": [...]}`; the event string is the metric's **`definition.event`**, not its display
  name. `guardian sim --list-metrics` prints the map.
- **A `sim` dry run makes no call at all**, because an identity evaluation *is* the exposure
  (`D-I4-03`). Arm inspection is the explicit `--probe N`.

### Carried forward, not forgotten

| Item | Where it lands | Why not now |
| --- | --- | --- |
| ~~**S9b**~~ | **answered at I8** | No visible lag; `complete/` sets `experiment_rollout` to null; every identity, unseen ones too, gets the base state at once |
| `timestamp_unit` seconds vs milliseconds | stays a flag | The identities endpoint 403s to the master key, so attribution cannot be confirmed from the API side (`D-I4-08`). Test instrument only |
| Metric 381's ceiling back to ~0.02 | before real payment traffic | `D-I5-02`; demo traffic makes a realistic ceiling mask the harm verdict |
| 429 / timeout shape never observed live | **I6 soak** | Never seen; record it in `SPIKE_FINDINGS.md` if the soak meets one |
| ~~`verdicts.py` folded into `report.py`~~ | **declined at I12** | `D-I12-02`: cosmetic, no duplication, and it is the path that produces every verdict — not worth touching in the final milestone |
| `min_runtime_hours: 0`, `allow_unknown_srm: true` | stay as they are | Both marked demo-only. `srm_p_value` is null on **every** live experiment, so `allow_unknown_srm: false` would make the whole project DATA_UNTRUSTED — this is a property of the instance, not a choice |

## 6. Facts that cost real time to establish — do not re-measure

- **Phase 2b is NOT broken.** Every test file measured came back green. It is git/subprocess-slow
  on Windows, because each cleanup/publish/crash test creates a real git worktree and runs the demo
  app's own `pytest` as a baseline (`D-2B-42`), ~4–10 s per test, worsened by `D-2B-57` (Windows
  file locks) and `D-2B-43` (`core.autocrlf` off per worktree).
- **Measured suite (I0 baseline).** Mini-Graph 1 22/22 in 1.6 s. Phase 2b per file:

  | Tier | Files | Tests | Time |
  | --- | --- | --- | --- |
  | A — stats 52, policy 17, approvals 12, store 20, gateway 40, sources 16, b1 9 | 7 | 166 | ~7 s |
  | B — fixtures 23, monitor 37, apply 21, proposal 29, sandbox 10 | 5 | 120 | ~38 s |
  | C — cleanup_crash 22 (376 s), publish 25 (229 s), cleanup 32 (136 s), apply_crash 22 (122 s), finish_crash 7 (57 s), scenarios 12 (28 s) | 6 | 120 | ~948 s |

  **Whole suite: 428 tests, 0 failures. Run per mark, never bare `pytest`.** (I0 said 406 across 18
  files; `test_proposal_crash.py` had been missed — 19 files, corrected at I1 by `D-I1-08`.)
- **Why the slow tier is slow — measured, so do not re-investigate.** `import langgraph.graph`
  costs **2,743 ms** in a fresh interpreter (pydantic 236 ms, yaml 216 ms, rich 145 ms, bare
  interpreter 200 ms). `guardian.app` is 2,716 ms, essentially all langgraph. A `git worktree
  add`+`remove` is ~0 ms and the demo app's own tests run in 0.02 s. The cost is ~2.7 s of import
  tax **per spawned process**, and the crash tests spawn processes on purpose. `guardian.cli` is
  187 ms because the CLI already dispatches lazily — leave that alone (`D-I1-07`).
- **Slow tier: `-n 4 --dist loadfile`, ~16 min, and parallelism does not help.** Measured over all
  six files: `-n 4` 989 s green · `-n 8` 468 s but flaky (`WinError 5` from `CreateProcess`) ·
  `-n 16` worse. The earlier "296 s at `-n 8`" was over five files, before `test_proposal_crash.py`
  was found, and does not hold (`D-I2-09`).
- **`test_scenarios` does not cover S1–S14** despite its name and its 28 s. It asserts all 14 are
  registered but parametrises six (S1, S4, S5, S6, S7, S9); the other eight run only under
  `guardian demo run all`, which no pytest file calls (`D-I1-05`). The milestone gate must call the
  runner itself.
- **`guardian demo run all` is cheap: 14/14 PASS, 60 checks, 125 s** (S13 crash_safety 55.8 s
  dominates; nine scenarios are under 1.5 s). The ~16 min belongs to the *pytest* slow tier, which
  rule 7 never names. Hence the standing offer `D-I1-03a` to run S1–S14 per commit too.
- **Phase 2b's layout is flat**, not the plan's §5 nested layout. There is no `mapping.py`,
  `models.py`, `llm.py` or `graphs/` package to copy (`V1`).
- **Raw Flagsmith field names are in 14 Phase 2b modules** (~76 uses), `stats.py` among them with
  17. Acceptance test X2 is therefore a refactor, not a move (`V2`, `D-I0-04`).
- **The fixtures differ byte-for-byte between sub-projects** only because Phase 2b redacted owner
  emails and names (`D-2B-10`). Use the Phase 2b copies; Mini-Graph 1's are unredacted (`D-I0-03`).
- **`fixtures/meta.json` holds a real environment client api_key.** Import it only with the key
  replaced by `fs_test_FAKE_0000` (`D-I0-02`, Q4).
- **The end-experiment route is settled** and is not an MCP tool: Management API
  `POST /api/v1/environments/{env_key}/experiments/{id}/complete/`. It also decides what the flag
  serves, so end + serve-to-everyone is one atomic, irreversible call (`D-2B-06`, 2b B1 S4).
- **`chance_to_win` direction semantics are still UNVERIFIED** and gate G5. Settled at **I4 (S3)**.
  Until then `win_probability_semantics` stays as-is and the no-action branch is taken.
- **Experiment tools are keyed by `environment_api_key`, not `project_id`** (B0 Q1). The walk is
  project_id → `list_project_environments` → per-environment `api_key` → `list_experiments`.
- **`tools/list` succeeds with a bad key.** Validate credentials with `list_organizations`
  instead (plan §7 step 2, B0).
- Test data: org 41666, project 55611, Development 119158 (has experiments 438 running / 410
  created), Production 119157 (refused by id and by name markers).

## 7. Invariants that must never be quietly broken

1. No Flagsmith write, `git push` or PR without a valid approval token bound to plan hash and
   evidence hash. Never merge. Never enable auto-merge.
2. `GUARDIAN_MODE=dry_run` is the default.
3. The LLM never decides a verdict — `stats.py` does.
4. No secrets in graph state, SQLite, checkpoints, logs, fixtures, prompts, commits or PR text.
5. Never ask the user to paste a key into chat; never read `.env` or the keyring. Build
   `guardian setup` and tell them to run it.
6. Order of operations: shift traffic → clean code → merge and deploy → delete the flag **last**.
7. Never invent a tool name, parameter, endpoint or field. Unverified ⇒ mark `UNVERIFIED` and take
   the no-action branch.
8. Commit per milestone as `Ix: <what>`; write `checkpoints/Ix.md` every milestone; **stop at every
   human checkpoint** and wait for "continue".

## 8. Which model to use per milestone

Rationale: use the cheaper model where the work is *mechanical, well-specified and cheaply
verified by tests*; use the stronger model where a wrong judgment is **expensive or irreversible** —
statistical semantics, irreversible writes, crash/resume correctness, and anything that validates
an LLM's own output.

| I | Milestone | Model | Why |
| --- | --- | --- | --- |
| I0 | Inventory and freeze | ~~Opus~~ (done) | Judgment-heavy: reconciling 11 plan-vs-code conflicts. Sonnet would likely have taken the plan's claims at face value |
| **I1** | Merge into one repo | **Sonnet**, except one slice | File moves, import rewrites, test re-pointing — mechanical and test-verified. **Switch to Opus** for the `mapping.py` / `stats.py` boundary (`D-I0-04`): a wrong cut there corrupts every verdict downstream |
| **I2** | Setup wizard, broker, doctor | **Mixed** | Wizard steps, validators and `doctor` checks are formulaic → **Sonnet**. The credential broker, the redactor and the non-interactive **fail-closed** path are security-critical → **Opus**, and let Opus write the secret-canary test |
| **I3** | Live read path and report | **Sonnet** | Finishing a specified fetch + a read-only report. Shapes are already recorded in `SPIKE_FINDINGS.md`, and the drift test catches mistakes. Keep the per-experiment error isolation under review |
| **I4** | Live spikes | **Opus** | The point of I4 is *interpreting* live behaviour (S3 `chance_to_win` direction). This sets `win_probability_semantics`, which gates G5 and therefore every harm verdict. Highest reasoning-per-line in the project |
| **I5** | Verdicts on live data | **Opus** | Statistical judgment: the verdict ladder, Wilson ceilings, criticality and `primary_metric_map`. Being subtly wrong here is invisible and dangerous. **Done: no v3 migration was needed** - I5 added values, not schema keys, so `policy_version` stays 2 |
| **I6** | Monitor soak, read-only | **Sonnet** | A 30-minute read-only soak and a dedupe check. Long, cheap, low-judgment. Good candidate to run in the background |
| **I7** | Proposal graph to the gate | **Opus** | `kill -9`-and-resume correctness, interrupt semantics, SUPERSEDED on stale evidence, token binding. Concurrency and crash-recovery bugs survive green tests |
| **I8** | Real end experiment and shift | **Opus** | The first **irreversible** live write (`complete/` ends the experiment *and* redirects traffic). Partial-state handling, read-back, identity probe. Do not economise here |
| **I9** | Cleanup on the real repo | **Mixed, lean Opus** | Plumbing (worktrees, baseline runs) → Sonnet. But the code that *validates the coder model's diffs* — locality, `keep_patterns`, residual references, mutation refusal — is Opus work: it is the guard on another model's output |
| **I10** | Real PR, finish, flag deletion | **Mixed, lean Opus** | Mostly already built in 2b. **Opus** for the A4 gate, head-SHA verification and the delete-confirmation path (irreversible, takes evaluation data with it); Sonnet for the surrounding plumbing |
| **I11** | Web and Slack channels | **Sonnet** | Standard FastAPI + CSRF + SSE, with no decision logic in the page. Well-trodden |
| **I12** | Hardening, chaos, docs | **Mixed** | README, demo runbook, `demo run all` → **Sonnet**. The chaos invariants and the fault table → **Opus**, since that is where latent safety bugs actually surface (`D-2B-55` was found exactly this way) |

**Rules of thumb for this project**

- **Irreversible or live-write milestones (I8, I10) → always the stronger model.** The cost of one
  bad decision exceeds the whole session's token cost.
- **Anything that decides a number or a verdict (I4, I5) → stronger model.** `stats.py` is the only
  thing standing between live traffic and a wrong rollout.
- **Anything that polices another model's output (I9) → stronger model.** A weak guard on a strong
  generator is the worst combination.
- **Mechanical, specified, test-covered work (I1, I3, I6, I11) → Sonnet.** These are the bulk of
  the line count and the cheapest wins.
- Switch mid-milestone where the table says "mixed" — do the plumbing cheaply, then switch up for
  the named slice. Use `/model` to change.
- Whatever the model, the human checkpoints do not move: a cheaper model does **not** mean a
  skipped checkpoint.
