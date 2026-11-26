# PROGRESS.md — resume point

**Read this file first, and only this file, when starting a milestone.** It exists so no session
has to re-read the two sub-projects, re-run the suites or re-derive the facts below. If something
here is wrong, the code wins — fix this file in the same commit.

Last updated: **I8 unblocked; one irreversible step is the person's** · 2026-11-26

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
- `rg` is on PATH. **`gh` is not** — GitHub stays on a fine-grained token through I10 (`V10`).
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
| I7 | Proposal graph to the gate on live evidence, dry run | **Yes** | **BUILT, awaiting your checkpoint** (replay of 661, `D-I7-01`) |
| I8 | Real end experiment and traffic shift in the sandbox | **Yes** | **BUILT + verified against a stub. Live proposal `prop_1355fb3f53ee` is waiting; the irreversible `END 661` is the person's** |
| I9 | Cleanup on the real target repo, no push | **Yes** | not started |
| I10 | Real PR, `guardian finish`, flag deletion | **Yes** | not started |
| I11 | Web channel, optional Slack channel | no | not started |
| I12 | Hardening, chaos, README, demo runbook | **Yes** (final) | not started |

## 5. Resume point — what to do next

**I8's code is built, tested and committed. No live write has been made: the typed `END 661` is the person's.
Read `checkpoints/I8.md` first.**

`stale_results` is solved: results only carry an `as_of` from the last recompute, and the instance has verified
routes to ask for one. `guardian refresh [ids]` does it (202 live; 429 is a ~120 s per-experiment cooldown, not a
failure). Events were never missing - a warehouse connection holds 15,920 of them from the person's own testing app
(`D-I8-09`, `D-I8-10`). **661 reads live SEVERE_HARM and a rollback proposal `prop_1355fb3f53ee` is waiting.**
Refresh before any live review: evidence goes stale in 30 minutes and `apply_plan` re-checks before writing.
Ignore the I6-era text below. I6: `guardian watch --live` is read-only and ends with a soak check; event storage is OFF on Development (`D-I6-03`), so every live experiment reads DATA_UNTRUSTED and no live proposal exists yet - see `checkpoints/I6.md`. Say "continue to I7" and ignore the I6 section below. A new session needs
nothing beyond this file: no extra context, no pasted output, no re-reading the sub-projects. Say
"continue to I6" and follow §1's read-this-much rule.

### State of the world, in one block

- Profile **sandbox**, org 41666, project **55611**, environment **119158 Development** only.
  Production 119157 is never written. Credentials are in the user's keyring; this build never reads
  `.env` (rule 6), so live commands work from any terminal where setup has been run.
- Gates: fast gate **424 passed / 1 skipped**; `guardian demo run all` **14/14, 60/60 checks**.
- **No write of any kind has been made to Flagsmith yet.** Everything so far is read-only.
- Live experiments and their verdicts under the approved policy:

  | id | feature | verdict | why |
  | --- | --- | --- | --- |
  | 661 | payment_failure_guard | **SEVERE_HARM** (HIGH, ALERT) → `create_rollback_proposal` | the S3 witness; ceiling breached on the variant only |
  | 657 | parity_check | INCONCLUSIVE | A/A noise check, primary metric 643 |
  | 410 | payment_button_copy | DATA_UNTRUSTED | status `created`, null results |
  | 494, 495, 496, 654 | — | DATA_UNTRUSTED | `stale_results`: nothing sends them traffic (`D-I5-04`) |

### I6 — the monitor graph on live data, read-only soak

1. **Wire `RESULTS_SOURCE=mcp`.** `app.build_runtime` currently raises
   `NotWired("RESULTS_SOURCE=mcp is wired in B6 (sandbox); use RESULTS_SOURCE=fixtures")`. That is
   the first job: build the runtime around `McpResultsSource` instead of `FixtureResultsSource`.
   The source itself is finished and tested — only the wiring is missing.
2. **Run the soak read-only.** `GUARDIAN_MODE=dry_run` is the default and must stay it (rule 3).
   The soak must reach no proposal and make no write; it is there to prove the monitor is stable
   over many cycles against a real API.
3. **Watch for the dedupe behaviour** — the same experiment seen on consecutive cycles must not
   produce duplicate records. `confirmation_cycles: 1` today.
4. **Two things that will come up.** Live reads **time out intermittently** — several
   `get_experiment*` calls returned `ReadTimeout` during I4 and I5 and succeeded on a re-run; the
   per-experiment isolation means one failure never stops the others, so re-run rather than treating
   a timeout as a finding. And the soak is the first thing likely to meet a **429**, which the read
   gateway retries with bounded backoff (`V7` resolved); if one is seen, record the shape in
   `SPIKE_FINDINGS.md` — it has never been observed.
5. **Expect most experiments to read DATA_UNTRUSTED** on `stale_results`. That is the approved
   behaviour, not a bug. If the soak needs a live experiment to reach a real verdict, refresh it
   with `guardian sim --send` rather than raising `max_results_age_minutes`.
6. **DoD:** the monitor runs many cycles against live Flagsmith, read-only, with no duplicate
   records and no write. **No human checkpoint** — I6 is the one milestone in this stretch without
   one, so go straight on to I7 when it is green.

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
| **S9b** — what is served in the seconds right after `complete/` | **I8** | Needs a real write and an approval token (rule 2); I8 makes that write anyway (`D-I4-07`) |
| `timestamp_unit` seconds vs milliseconds | stays a flag | The identities endpoint 403s to the master key, so attribution cannot be confirmed from the API side (`D-I4-08`). Test instrument only |
| Metric 381's ceiling back to ~0.02 | before real payment traffic | `D-I5-02`; demo traffic makes a realistic ceiling mask the harm verdict |
| 429 / timeout shape never observed live | **I6 soak** | Never seen; record it in `SPIKE_FINDINGS.md` if the soak meets one |
| `verdicts.py` folded into `report.py` | I12 | Cosmetic; `explain`/`live_detail` now live there too |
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
