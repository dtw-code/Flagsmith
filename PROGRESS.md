# PROGRESS.md — resume point

**Read this file first, and only this file, when starting a milestone.** It exists so no session
has to re-read the two sub-projects, re-run the suites or re-derive the facts below. If something
here is wrong, the code wins — fix this file in the same commit.

Last updated: **I0 complete, Q1–Q4 answered** · 2026-11-26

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

Both sub-projects have their own Python 3.13.0 venv. This repo has **no venv yet** — I1 creates
one from the single merged lock file.

This repo now has its own `.venv` on Python 3.13.0, built from `requirements.txt`. The two gates:

```powershell
.venv\Scripts\python.exe -m pytest -q -m "unit or fixtures"
```

```powershell
.venv\Scripts\python.exe -m pytest -q -m slow -n 8
```

```powershell
.venv\Scripts\python.exe -m guardian demo run all
```

Fast gate ~54 s (298 tests) · slow tier ~5 min at `-n 8` · `demo run all` ~2.5 min (the real
S1–S14 lock). Never run a bare `pytest`: it is the whole 428 and takes ~16 min serially.

- The `python` on PATH is msys and **has no pip** — always use a venv's `python.exe` (`D-M1-02`).
- `rg` is on PATH. **`gh` is not** — GitHub stays on a fine-grained token through I10 (`V10`).
- `dart`/`flutter` are present but unused: the demo app is Python + Streamlit (`V3`).
- Git Bash rewrites a leading `/api/...` argument — use `MSYS_NO_PATHCONV=1` (2b B1).

## 4. Status board

| I | Goal | Checkpoint | State |
| --- | --- | --- | --- |
| **I0** | Inventory and freeze both repos | **Yes** | **DONE** — Q1–Q4 answered (`D-I1-01..04`); awaiting an explicit "continue" |
| I1 | One repo, one package, both suites green, no behaviour change | no | **NEXT** — unblocked |
| I2 | Setup wizard, credential broker, merged `doctor` | **Yes** | not started |
| I3 | Live read path and `guardian report` | **Yes** | not started |
| I4 | Live spikes on a real seeded experiment | **Yes** | not started |
| I5 | Verdicts on live data, thresholds approved | **Yes** | not started |
| I6 | Monitor graph live, read-only soak | no | not started |
| I7 | Proposal graph to the gate on live evidence, dry run | **Yes** | not started |
| I8 | Real end experiment and traffic shift in the sandbox | **Yes** | not started |
| I9 | Cleanup on the real target repo, no push | **Yes** | not started |
| I10 | Real PR, `guardian finish`, flag deletion | **Yes** | not started |
| I11 | Web channel, optional Slack channel | no | not started |
| I12 | Hardening, chaos, README, demo runbook | **Yes** (final) | not started |

## 5. Resume point — what to do next

**I0 is complete and Q1–Q4 are answered (`D-I1-01..04`). Nothing blocks I1 except the explicit
"continue"** that the plan requires at a human checkpoint. Plan §11 Q1–Q7 stay open until the I2
checkpoint, where `guardian setup` needs them.

The four answers, because I1 depends on all of them:

| | Decision |
| --- | --- |
| **X2** | Satisfy it at `stats.py`'s boundary (it takes the evidence snapshot); `flagstore.py` and `sandbox.py` are **exempt**, and the exclusion list is asserted in the test (`D-I1-01`) |
| **Tier C** | Deferred — I9 (cleanup, git, coder, flagscan), I10 (github, finish), I12 (chaos). I1 moves tier A+B only (`D-I1-02`) |
| **Lock** | `pytest -m "unit or fixtures"` per commit; slow tier **plus `guardian demo run all`** per milestone (`D-I1-03`) |
| **meta.json** | Import with `fs_test_FAKE_0000`; I2 canary scans for the real value (`D-I1-04`) |

**Then I1, in this order:**

1. Create the venv and **one** merged lock file. No version clash exists: both venvs are Python
   3.13.0 with identical `langgraph==1.2.24`, `mcp==2.3.0`, `httpx==0.28.1`, `PyYAML==6.0.4`,
   `pytest==9.2.0`; Mini-Graph 1 adds `pydantic==2.14.4`, `langchain-core`, `langchain-openai`.
   Mini-Graph 1 has no dependency file of its own (`V11`).
2. Copy Phase 2b **tier A then tier B** (`INTEGRATION_MAP.md` §2.2) into the §5 layout. Tier C
   (cleanup, github, finish, chaos) stays frozen until I9/I10/I12 (`D-I0-08`).
3. Copy Mini-Graph 1 under `_import/mini1/` in **one** commit naming source SHA `cc80666`, then
   move modules out one at a time with their tests. `_import/` must be **empty and deleted by the
   end of I3** (plan §4) — it is an acceptance test (X3).
4. Introduce `guardian/mapping.py` and move raw-key reads behind it (`D-I0-04`, subject to Q1).
5. Re-point the Mini-Graph 1 tests, add the pytest marks (`unit`, `fixtures`, `sandbox`, `live`,
   plus `slow` per `D-I1-03`).
6. Add the test that keeps `D-I1-05` honest: assert the parametrised scenario list equals the
   registered one, or name the excluded scenarios and why.
7. **DoD:** `pytest -m "unit or fixtures"` green; `guardian demo run all` green for S1–S14; the
   regression lock starts here.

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
- **Use `-n 8` for the slow tier, never `-n 16`.** 920 s serial → 296 s at `-n 8`; `-n 16` is
  *slower* because the tests spawn their own subprocesses and oversubscribe the 16 cores.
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
| **I5** | Verdicts on live data | **Opus** | Statistical judgment: the verdict ladder, Wilson ceilings, criticality, `primary_metric_map`, and a policy migration to v3. Being subtly wrong here is invisible and dangerous |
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
