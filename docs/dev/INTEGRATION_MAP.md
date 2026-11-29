# INTEGRATION_MAP.md

Written at **I0**. Maps every file of the two reference sub-projects to its verb (§4 of the
Integrated Build Plan) and its target path in this repository.

**Rule:** where the code differs from the plan, **the code is the truth** and the difference is
recorded here. Verbs: `keep` (move as is) · `merge` (combine two versions) · `finish` (complete
unbuilt work) · `replace` (swap a slice-only piece) · `drop` (delete after the merge) ·
`defer` (bring in at the milestone that needs it — new verb, see D-I0-07).

## 0. Sources, frozen

| Sub-project | Folder (not committed) | HEAD | Tag | Suite at I0 |
| --- | --- | --- | --- | --- |
| Mini-Graph 1 | `flagsmit_phase1_dummy/` | `cc8066695c9ada0205887fec3d81e5f0bd81bd44` | `pre-integration` | 22 passed / 1.6 s |
| Phase 2b | `flagsmith_pahse2_dummy/` | `b8c89f96def7026e0faf744aa74ebea913b3c7c5` | `pre-integration` | see §4 (no file failed) |

Both folders are in `.gitignore` and are reference-only, per the user's instruction. Nothing in
this repository imports from them at run time; code is copied in, module by module, with its tests.

## 1. Deviations from the plan found at I0 (the important ones)

| # | Plan says | Code actually | Consequence |
| --- | --- | --- | --- |
| **V1** | §5 layout: `gateway/core.py`, `sources/`, `graphs/`, `cleanup/`, `llm.py`, `models.py`, `mapping.py` | 2b is **flat**: `gateway.py`, `sources.py`, `monitor_graph.py`, `proposal_graph.py`, `cleanup_graph.py`, `cleanup.py`, `coder.py`, `shapes.py`, `verdicts.py`. No `mapping.py`, no `models.py`, no `llm.py`, no `graphs/` package | I1 is a real restructure, not a copy. The mapping in §2 below is the authority |
| **V2** | §4: `mapping.py` is "the only file that knows raw field names"; X2 asserts it | In 2b, raw Flagsmith keys appear in **14 modules, ~76 occurrences** — `flagstore.py` (21), `stats.py` (17), `plans.py` (10), `proposal_graph.py` (9), `sandbox.py` (8), … Mini1 confines them to `mapping.py` (12) | X2 is a **substantial refactor of 2b**, and it collides with "`stats.py` keep (2b), no logic change". Needs a decision — see D-I0-04 and Q1 |
| **V3** | §4: cleanup "Language packs (**Dart** first)" | Demo app is **Python + Streamlit** (`fixtures/demo_app/app.py`, `shop.py`, `pytest.ini`); 2b DECISIONS 8 already changed this ("Python pack first with pytest, Dart pack deferred") | Plan §4 is stale. Python pack first. Dart is on this machine but unused |
| **V4** | §6: `cleanup.yaml` at repository root | Only `fixtures/demo_app/cleanup.yaml` exists; root `cleanup.yaml` and `guardian.yaml` do **not** exist | `guardian.yaml` + root `cleanup.yaml` are new work in I2, as planned — but `doctor` cannot already be checking them |
| **V5** | §0: Mini1 "Not built: B3 real fetch, B4 report, B5 narrator" | `nodes/render_report.py` (45 lines, minimal) and `nodes/narrate.py` (3-line stub) **do exist**; `fetch_experiment.py` is a 14-line stub as claimed | B4 is partly started, B5 is a stub. `finish`, not `new` |
| **V6** | §3: Mini1 fixtures "same bytes as 2b's `fixtures/real/`?" | **All 12 shared payloads differ byte-for-byte.** Cause is benign: 2b DECISIONS 10 redacted owner emails/names. `meta.json` is identical | Deduplicate by *content after redaction*: keep 2b's redacted copies, drop Mini1's unredacted ones. See D-I0-03 |
| **V7** | §4: gateway "no retry on 401/403/404" | Mini1 `gateway.py` does **not retry on any status < 500**, which silently includes **429** | 429 is never retried today. B0 Q7 never observed a 429, so it is UNVERIFIED either way. See Q2 |
| **V8** | §3: Mini1 to record its transport choice in `DECISIONS.md` | Done: official `mcp` SDK 2.3.0, Streamable HTTP, private asyncio thread behind a sync gateway | No action; carried over as D-M1-01 |
| **V9** | §1 rule 7: "S1–S14 … must stay green **after every commit**" | The scenario/crash/cleanup suite is **git- and subprocess-bound on Windows**: `test_cleanup` 136 s, `test_finish_crash` 57 s, and 4 more files exceed 110 s. A per-commit full run costs >10 min | The lock as written is unaffordable per commit. See D-I0-07 and Q3 |
| **V10** | 2b DECISIONS 5: "`gh` and `rg` not on PATH" | `rg` **is** now on PATH; `gh` is still **missing**. `dart`/`flutter` present | `gh` still absent → GitHub stays token/fake until I10 (plan §7 step 6 already allows a token instead of `gh`) |
| **V11** | §3: compare both dependency lists for clashes | Mini1 has **no** `requirements.txt`/`pyproject.toml` at all | One lock file is created in I1 from the union. **No version clash:** both venvs are Python 3.13.0 with identical `langgraph==1.2.24`, `mcp==2.3.0`, `httpx==0.28.1`, `PyYAML==6.0.4`, `pytest==9.2.0`. Mini1 additionally has `pydantic==2.14.4`, `langchain-core`, `langchain-openai` |

## 2. File-by-file map

### 2.1 Mini-Graph 1 → this repository

| Source file | Verb | Target | Note |
| --- | --- | --- | --- |
| `mini1/gateway.py` | **merge** | `guardian/gateway/core.py` | Read-path behaviours (retry/backoff, no-retry <500, 300 s results cache, redaction, `record`) fold into 2b's gateway. 2b's write path stays byte-for-byte |
| `mini1/transport.py` | **keep** | `guardian/gateway/mcp_client.py` | The transport proved live. Supersedes 2b `adapters/mcp_client.py` (48 lines, untested — 2b D37) |
| `mini1/mapping.py` | **merge** | `guardian/mapping.py` | Becomes the single raw-field boundary. Absorbs the raw-key reads now spread over 14 2b modules (V2) |
| `mini1/state.py` | **merge** | `guardian/models.py` | pydantic `ExperimentSummary`/`ArmResult`/`MetricResult`/`ExperimentSnapshot`/`RunError` + `GraphState`. Merges with 2b `shapes.py`. §3's expected fields are all present |
| `mini1/runtime.py` | **merge** | `guardian/app.py` | Environment api-keys live on the runtime object, never in graph state (D-M1-04) |
| `mini1/nodes/init_run.py` | **merge** | `guardian/graphs/monitor.py` | Renamed to Phase 2 node names |
| `mini1/nodes/bootstrap_clients.py` | **merge** | `guardian/graphs/monitor.py` | " |
| `mini1/nodes/discover_experiments.py` | **merge** | `guardian/sources/mcp.py` | The org→project→env→experiments walk becomes `McpResultsSource.discover()` |
| `mini1/nodes/select_next.py` | **merge** | `guardian/graphs/monitor.py` | 5 lines; 2b's monitor queue loop already covers it |
| `mini1/nodes/fetch_experiment.py` | **finish** | `guardian/sources/mcp.py` | 14-line **stub**. Becomes the B3 real fetch in **I3** |
| `mini1/nodes/render_report.py` | **finish** | `guardian/report.py` | Minimal (45 lines). Becomes `guardian report` in **I3** (V5) |
| `mini1/nodes/narrate.py` | **drop** | — | 3-line stub; 2b `messages.py` + `coder.py` already own narration |
| `mini1/graph.py` | **drop** | — | Replaced by 2b's monitor graph (plan §4) |
| `mini1/cli.py`, `mini1/__main__.py` | **drop** | — | Replaced by `guardian report` + 2b `cli.py` |
| `mini1/nodes/__init__.py`, `mini1/__init__.py` | **drop** | — | Package shims for a layout that goes away |
| `fixtures/*.json` (12 payloads) | **drop** | — | Unredacted duplicates of `fixtures/real/` (V6) |
| `fixtures/meta.json` | **keep** | `fixtures/real/meta.json` | Byte-identical to 2b's — but see D-I0-02: it names an environment client key |
| `tests/test_b1.py` (163 ln) | **merge** | `tests/unit/test_gateway_read.py` | Re-pointed at the merged gateway; the write-style-refusal tests are the valuable part |
| `tests/test_b2.py` (94 ln) | **merge** | `tests/fixtures/test_discovery.py` | Offline discovery run; part of the regression lock |
| `tests/conftest.py`, `tests/__init__.py` | **merge** | `tests/conftest.py` | Merge into 2b's conftest |
| `spike_b0.py` | **keep** | `spikes/b0_read.py` | Kept for the I3 drift check and the I4 re-listing |
| `SPIKE_FINDINGS.md` | **merge** | `SPIKE_FINDINGS.md` | Its B0 section is textually identical to 2b's; the merged file keeps one copy |
| `DECISIONS.md` (7 entries) | **merge** | `DECISIONS.md` | Renumbered `D-M1-01..07` |
| `progress.md` | **drop** | — | Superseded by `checkpoints/` |
| `.env.example` | **merge** | `.env.example` | Union of both, names only |
| `.gitignore` | **merge** | `.gitignore` | Already written, with both sub-projects excluded |
| `out/`, `.venv/`, `.pytest_cache/` | **drop** | — | Runtime artifacts |

### 2.2 Phase 2b → this repository

Tiers come from the measured suite (§4) and drive **when** a module is imported — see D-I0-07.
**A** = decision core, fast, import in I1. **B** = graph/CLI layer, import in I1.
**C** = git/subprocess-bound, `defer` to the milestone that needs it.

| Source file | Lines | Tier | Verb | Target | Note |
| --- | --- | --- | --- | --- | --- |
| `guardian/stats.py` | 348 | A | keep | `guardian/stats.py` | Verdict ladder. **52 tests green.** No threshold literals (AST test, 2b D14). Raw-key reads must move out (V2) |
| `guardian/policy.py` | 191 | A | keep | `guardian/policy.py` | **17 tests green.** Gains the §6 keys and `policy_version: 3` in I5 |
| `guardian/verdicts.py` | 78 | A | ~~merge into `stats.py`~~ → **defer to `report.py` (I3)** | `guardian/report.py` | **Corrected at I1 by reading it.** It holds no verdict types: it is the *renderer* for `guardian verdicts` / `verdicts-detail` (`dummy_steps`, `real_evidence`, `table`, `render`, `detail`). It is a view over `stats`, so folding it into `stats.py` would put presentation inside the decision engine. It belongs with the read-only reporting surface, which `report.py` becomes in I3. Left where it is in I1 |
| `guardian/approvals.py` | 134 | A | keep | `guardian/approvals.py` | HMAC mint/verify. **12 tests green** |
| `guardian/store/{db,audit}.py`, `schema.sql` | 377 | A | keep | `guardian/store/` | Append-only triggers, hash chain. **20 tests green**, `audit verify` passes |
| `guardian/gateway.py` | 303 | A | merge | `guardian/gateway/core.py` | Write path **byte-for-byte**; Mini1 read behaviours added. **40 tests green** |
| `guardian/sources.py` | 202 | A | merge | `guardian/sources/{base,fixture}.py` | `ResultsSource` seam + `FixtureResultsSource`. **16 tests green**. `McpResultsSource` is I3 |
| `guardian/toolpolicy.py` | 57 | A | keep | `guardian/gateway/toolpolicy.py` | Read/write gating (2b D2, D19) |
| `guardian/redact.py` | 60 | A | keep | `guardian/gateway/redact.py` | One redactor; fed by the I2 credential broker |
| `guardian/shapes.py` | 46 | A | ~~merge into `models.py`~~ → **keep** | `guardian/shapes.py` | **Corrected at I1 by reading it.** Not data models: `shape()` and `diff()` reduce a payload to its key structure for the contract and **drift** checks (`doctor --live --check-drift`, I3). Merging it into `models.py` would confuse "our types" with "the shape of their payloads". Stays its own module; `models.py` is built from Mini-Graph 1's `state.py` alone |
| `guardian/mgmt_routes.py` | 26 | A | keep | `guardian/gateway/mgmt_api.py` | The `ALLOWED` route list (2b D7); the S4 `complete/` route lives here |
| `guardian/monitor_graph.py` | 316 | B | merge | `guardian/graphs/monitor.py` | **37 tests green / 10 s.** Absorbs Mini1's node names + "errors never fatal" |
| `guardian/proposal_graph.py` | 618 | B | keep | `guardian/graphs/proposal.py` | P1–P13. **29 tests green / 12 s** (plus `test_apply` 21 / 10 s) |
| `guardian/plans.py` | 143 | B | keep | `guardian/plans.py` | Plan building + placeholders (2b D33) |
| `guardian/channels/{base,cli,scripted}.py` | 146 | B | keep | `guardian/channels/` | `CliChannel` gains `getpass` broker prompts in I2 |
| `guardian/messages.py` | 113 | B | keep | `guardian/messages.py` | Narrator templates |
| `guardian/review.py` | 93 | B | keep | `guardian/review.py` | The `guardian review` retry path |
| `guardian/app.py` | 88 | B | merge | `guardian/app.py` | Runtime wiring; merges Mini1 `runtime.py` |
| `guardian/doctor.py` | 101 | B | merge | `guardian/doctor.py` | Merged checks in I2 (cannot yet check `guardian.yaml`, V4) |
| `guardian/cli.py` | 243 | B | merge | `guardian/cli.py` | Gains `setup`, `report`, `gc`. Current surface in §3 |
| `guardian/adapters/fakes.py` | 25 | B | keep | `guardian/adapters/fakes.py` | |
| `guardian/adapters/flagstore.py` | 306 | B | keep | `guardian/adapters/flagstore.py` | Fake flag world (2b D35). **Highest raw-key count (21) — the V2 worst case** |
| `guardian/adapters/mcp_client.py` | 48 | B | **drop** | — | Untested (2b D37). Mini1's live transport replaces it (plan §4) |
| `guardian/adapters/sandbox.py` | 289 | B | keep | `guardian/adapters/sandbox.py` | **10 tests green / 4 s.** Hard-coded 119158/119157/`guardian_demo_` → `guardian.yaml` in I2 |
| `guardian/flagscan.py` | 79 | C | defer → I9 | `guardian/cleanup/locate.py` | Reference finder (2b D23) |
| `guardian/cleanup.py` | 295 | C | defer → I9 | `guardian/cleanup/{edit,verify}.py` | Edit validation (2b D40). **32 tests green but 136 s** |
| `guardian/cleanup_graph.py` | 592 | C | defer → I9 | `guardian/graphs/cleanup.py` | C1–C10 |
| `guardian/coder.py` | 123 | C | defer → I9 | `guardian/llm.py` | `OpenRouterCoder`; stub transport only (2b D45) |
| `guardian/adapters/git.py` | 202 | C | defer → I9 | `guardian/gateway/git.py` | Worktree safety (2b D43) |
| `guardian/adapters/github.py` | 177 | C | defer → I10 | `guardian/gateway/github.py` | No merge call (2b D46); `gh` absent (V10) |
| `guardian/finish_graph.py` | 282 | C | defer → I10 | `guardian/graphs/finish.py` | A4 deletion. **7 tests green / 57 s** |
| `guardian/scenarios.py` | 462 | C | keep | `tests/fixtures/scenarios.py` | S1–S14 regression lock — but see D-I0-07 on *when* it runs |
| `guardian/chaos.py` | 217 | C | defer → I12 | `guardian/chaos.py` | Fault harness (2b D54) |
| `guardian/__init__.py`, `__main__.py` | 2 | — | keep | same | |
| `policy.yaml` | — | A | keep | `policy.yaml` | `allowed_environments: [119158]` → read from config in I2 |
| `pytest.ini` | — | — | merge | `pytest.ini` | Gains the four marks of plan §9 plus `slow` (D-I0-07) |
| `requirements.txt` | — | — | merge | `requirements.txt` | Union with Mini1's installed set (V11) |
| `fixtures/real/` (51 files) | — | — | keep | `fixtures/real/` | Redacted; wins over Mini1's copies (V6) |
| `fixtures/dummy/`, `fixtures/demo_app/` | — | — | keep | `fixtures/` | The regression world. Demo app is **Python** (V3) |
| `tests/test_*.py` (24 files) | — | — | merge | `tests/{unit,fixtures,sandbox,live}/` | Marks per the §4 tiers |
| `tests/{conftest,helpers,live_helpers}.py`, `drive_*.py` | — | — | keep | `tests/` | |
| `spikes/{call,mgmt,shift_v2}.py`, `probe.sh` | — | — | keep | `spikes/` | Needed for the I4 re-spikes |
| `SPIKE_FINDINGS.md` (80 ln) | — | — | merge | `SPIKE_FINDINGS.md` | B0 + B1; B1 is the only source for the S4 route |
| `DECISIONS.md` (58 entries) | — | — | merge | `DECISIONS.md` | Renumbered `D-2B-01..58` |
| `README.md`, `checkpoints/B1..B9.md` | — | — | keep | `docs/dev/phase2b/` | Reference; rewritten in I12 |
| `.guardian/` | — | — | drop | — | Local runtime state |

## 3. CLI surface at I0 (recorded, as §3 requires)

```
guardian doctor [--fixtures] | verdicts | verdicts-detail | watch [--cycles N] [--advance]
  | inbox | review <proposal_id> | cleanup <proposal_id> | finish <proposal_id>
  | github seed-base|status|fake-merge <n> | demo init-repo
  | demo run <scenario|all|list> [--interactive] | demo chaos [--runs N] [--seed S]
  | sandbox seed|status|teardown | flags stale [--repo PATH]
  | audit show --proposal <id> | --experiment <id> | audit verify | fixtures advance|reset
```

Every command plan §3 expected is present (`watch`, `inbox`, `review`, `audit`, `flags stale`,
`finish`, `demo run`, `doctor`, `fixtures advance`). **Absent and therefore new work:** `setup` (I2),
`report` (I3), `gc` (I12). There is no `--help`; `guardian --help` prints `unknown command`.

## 4. Suite results at I0 (failures recorded, not fixed)

Mini-Graph 1 — `22 passed in 1.57s`, no failures.

Phase 2b — run **per file**, because a whole-suite run exceeded 10 minutes. **No file failed.**

| File | Tests | Time | Tier |
| --- | --- | --- | --- |
| `test_stats` | 52 | 0.2 s | A |
| `test_policy` | 17 | 0.2 s | A |
| `test_approvals` | 12 | 0.3 s | A |
| `test_store` | 20 | 1.8 s | A |
| `test_gateway` | 40 | 3.8 s | A |
| `test_sources` | 16 | 1.0 s | A |
| `test_b1` | 9 | 0.1 s | A |
| `test_fixtures` | 23 | 0.1 s | B |
| `test_monitor` | 37 | 10.4 s | B |
| `test_apply` | 21 | 10.1 s | B |
| `test_proposal` | 29 | 12.3 s | B |
| `test_sandbox` | 10 | 3.7 s | B |
| `test_scenarios` | 12 | 28.2 s | C* |
| `test_finish_crash` | 7 | 56.9 s | C |
| `test_apply_crash` | 22 | 121.9 s | C |
| `test_cleanup` | 32 | 135.8 s | C |
| `test_publish` | 25 | 229.5 s | C |
| `test_cleanup_crash` | 22 | **375.7 s** | C |
| `test_proposal_crash` | 22 | **not measured at I0 — missed** | C |

> **Correction made at I1.** This table originally claimed "406 tests, no file failed" across 18
> files. `tests/test_proposal_crash.py` was never run: it appears in none of the I0 timing passes,
> so the real file count is **19** and the test count was **22 short**. It was caught by the central
> mark table added in I1 (`D-I1-08`), which refuses to collect a test file that is not explicitly
> assigned a mark. Corrected figure, measured at I1: **428 tests.**

**Whole suite: 428 tests, 0 failures, ~16.5 min serial (~5 min at `-n 8`).** Tier A+B is 286 tests in ~45 s — the affordable
per-commit lock (`D-I0-07`, `D-I1-03`). Tier C is 120 tests in ~948 s.

\* `test_scenarios` is cheap only because it does **not** run S1–S14: it asserts all 14 are
registered but parametrises six (S1, S4, S5, S6, S7, S9). The other eight run only under
`guardian demo run all`, which no pytest file calls — so the per-milestone gate must invoke the
runner explicitly (`D-I1-05`).

**Diagnosis of the slowness: nothing is broken.** `test_cleanup` passes 32/32; it costs 136 s
because each test creates a real git worktree and runs the demo app's own `pytest` as a baseline
(2b D42: verification is judged against a baseline run in the same working copy). Per-test cost is
4–10 s of `git` plus subprocess spawn — the known Windows tax, aggravated by 2b D57 (Windows file
locks) and D43 (`core.autocrlf` off per worktree). It is a **cost** problem, not a **correctness**
problem, so no module is dropped because of it.

## 5. Hard-coded values to lift into `guardian.yaml` (I2)

| Value | Where | Becomes |
| --- | --- | --- |
| `119158` (Development) | `adapters/sandbox.py:2,10`, `policy.yaml:63` | `flagsmith.environments.sandbox.id` |
| `119157` (Production) | `adapters/sandbox.py:26`, `chaos.py:113` | refused by id **and** by `prod_name_markers` |
| `55611` (project) | `scenarios.py:332` | `flagsmith.project_id` |
| `guardian_demo_` | `adapters/sandbox.py:25,138,208,266`, `toolpolicy.py:27` | gateway allow rule, sandbox only |
| `PHdJ` (prod key prefix) | `chaos.py:113` | leak canary; keep, but drive it from config |

Mini-Graph 1 has **no** hard-coded ids — project and environment arrive as CLI arguments (D-M1-04).

## 6. `UNVERIFIED` markers carried forward

| Marker | Where | Settled at |
| --- | --- | --- |
| `win_probability_semantics` / `chance_to_win` direction | 2b `policy.py:57`, Mini1 `mapping.py` | **I4 (S3)** — the one that gates G5 |
| control arm keyed `control` | Mini1 `mapping.py:6` | I3 contract test |
| `srm_warning` has no boolean flag | Mini1 `mapping.py:72,73` | policy `allow_unknown_srm`; I5 |
| `is_primary` / `collecting_data` absent | Mini1 `mapping.py:74` | `primary_metric_map` in policy; I5 |
| status-filter casing server-side | Mini1 `discover_experiments.py:44` | filtered client-side; I3 |
| 429 / timeout behaviour | 2b `sources.py:37` | I4 re-spike (and V7) |
| no end-experiment tool | 2b `doctor.py:30` | **settled**: Management API `complete/` (2b B1 S4) |
| S6 serve-one-variation | 2b `toolpolicy.py:19` | **settled** in 2b B1 S6 |
| variation `key` label cannot be set | 2b B1 "Other" | pre-flight check only; I7 |
| S10 identity overrides not listable | 2b B1 | I4 |
