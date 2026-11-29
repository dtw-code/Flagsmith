# DECISIONS.md (merged)

**One merged copy** (plan rule 10). Three blocks, each with its own prefix so the original
numbering stays readable against the sub-projects' checkpoints:

| Prefix | Origin | Count |
| --- | --- | --- |
| `D-M1-nn` | Mini-Graph 1 `DECISIONS.md` | 7 |
| `D-2B-nn` | Phase 2b `DECISIONS.md` | 58 |
| `D-I0-nn` | Taken during integration milestone I0 | see below |

Where a 2b decision and the Integrated Build Plan disagree, the plan wins on **integration**
and Phase 2 wins on **behaviour**; the conflict and the rule that settled it are recorded here.

---

## D-I0: integration decisions taken at I0

**D-I0-01 — Base and direction.** Phase 2b is the base (plan §4): it holds every graph, the
store and the safety machinery (6,782 lines against Mini-Graph 1's 1,031). Mini-Graph 1 supplies
the live MCP transport, `mapping.py` and the report. Neither sub-project folder is committed to
this repository or pushed anywhere (user instruction); both are tagged `pre-integration` in place
and are reference-only.

**D-I0-02 — No secret is copied in, and `meta.json` is treated as one.** Neither `.env` was read
at I0 and neither will be (plan rule 6). `fixtures/meta.json` is identical in both sub-projects
but records an environment **client** api_key; it is imported only after the key is replaced with
a fake (`fs_test_FAKE_0000`), and the I2 secret-canary test scans for the real value.

**D-I0-03 — Redacted fixtures win.** All 12 shared B0 payloads differ byte-for-byte between the
sub-projects; the cause is 2b D-2B-10 (owner emails and names redacted). The plan asked to
"deduplicate by content hash. Keep both if they differ" — the hashes differ only because of the
redaction, so keeping both would re-introduce unredacted personal data. **Resolution:** keep only
the redacted 2b copies, drop Mini-Graph 1's, and record it here instead of in two fixture sets.

**D-I0-04 — X2 (raw field names only in `mapping.py`) is a real refactor, not a move.** 2b reads
raw Flagsmith keys in 14 modules (~76 occurrences), `stats.py` among them with 17. The plan says
both "`stats.py` keep (2b) — no logic change" (§4) and "no raw field name outside `mapping.py`"
(§9 X2). These cannot both hold. **Resolution for I1:** the mapping layer is introduced and
`stats.py` is changed to take the evidence snapshot only — a signature change at its boundary,
with its 52 tests kept green and its verdict logic untouched. `flagstore.py` and `sandbox.py`
model the *Flagsmith server*, not our evidence, so they are exempt from X2 and the grep test
excludes them, alongside `mapping.py` and the fixtures. Flagged for the I0 checkpoint as **Q1**.

**D-I0-05 — Mini-Graph 1 nodes do not survive as nodes.** Its five built nodes are smaller than
the 2b monitor graph that already does the same work (`init_run`, `bootstrap_clients`,
`select_next` total 71 lines). They fold into 2b's monitor graph and into `McpResultsSource`;
Phase 2 node names win (`fetch_evidence`, not `fetch_experiment`), per plan §4.

**D-I0-06 — Mini-Graph 1's transport replaces 2b's MCP client.** 2b `adapters/mcp_client.py`
(48 lines) has no test at all (2b D-2B-37); Mini-Graph 1's `transport.py` is the one proved
against the live server. The 2b file is dropped, as plan §4 directs.

**D-I0-07 — The regression lock runs the fast tier per commit, the slow tier per milestone.**
Plan rule 7 asks for S1-S14 plus the Mini-Graph 1 offline tests green "after every commit".
Measured at I0, that is unaffordable: `test_cleanup` alone takes 136 s, `test_finish_crash` 57 s,
and four more files exceed 110 s, because each test spawns real `git` worktrees and runs the demo
app's own `pytest` as a baseline (2b D-2B-42). **Nothing is broken** — no file failed.
**Resolution:** two gates, not one.

- **Per commit (the lock):** `pytest -m "unit or fixtures"` — tier A+B, 286 tests, ~45 s, plus
  the Mini-Graph 1 offline tests once they are re-pointed in I1. Red blocks the commit.
- **Per milestone, before the checkpoint:** add `-m slow` — the git/subprocess tier, including
  S1-S14 in full. Red blocks the milestone.

This keeps the plan's intent (no silent regression reaches a checkpoint) at a cost that allows
commits per milestone. It **relaxes a stated plan rule**, so it is flagged at the I0 checkpoint as
**Q3** and needs the user's approval before I1 relies on it.

**D-I0-08 — Tiering decides import order, so the heavy modules arrive at their own milestone.**
The user asked at I0 to take "only the clear useful modules" from Phase 2b. Read against the plan
this is an ordering decision, not a deletion: every 2b module is still wanted, but the
git/subprocess-bound cleanup, GitHub, finish and chaos modules (tier C, ~1,900 lines) are not
needed before I9, I10 and I12. They are marked `defer` in INTEGRATION_MAP §2.2 and stay in the
frozen sub-project until their milestone, so I1 restructures ~4,900 lines of tier A+B instead of
the whole 6,782 and the fast lock is green from the start. Nothing is dropped except the two files
superseded on their merits (D-I0-06 and Mini-Graph 1's `graph.py`/`cli.py`/`narrate.py`).

**D-I0-09 — I0 changed no code.** Only `.gitignore`, `.gitattributes`, the empty §5 layout and the
three merged documents were written; the two sub-projects were tagged but not modified. The suite
numbers in INTEGRATION_MAP §4 are therefore a true "before" baseline.

---

## D-I1: answers given by the user at the I0 checkpoint (2026-11-26)

These four were asked as Q1-Q4 in `checkpoints/I0.md` and answered by the user. They are binding
from I1 on; where one relaxes a rule of the Integrated Build Plan, that is noted.

**D-I1-01 - X2 is satisfied at the boundary; the fake backends are exempt.** (answers Q1,
confirms `D-I0-04`) `stats.py` is changed to take the evidence snapshot instead of reading raw
Flagsmith keys itself: a signature change at its boundary, with its verdict logic untouched and its
52 tests kept green. `adapters/flagstore.py` (21 raw keys) and `adapters/sandbox.py` (8) are
**exempt** from X2, because they deliberately imitate real Flagsmith payloads - they model the
server, not our evidence - so routing them through `mapping.py` would add a translation layer with
no safety gain. The X2 grep test therefore excludes `mapping.py`, `fixtures/`, `adapters/flagstore.py`
and `adapters/sandbox.py`, and that exclusion list is asserted in the test so it cannot grow quietly.
*Plan deviation: §9 X2 is narrowed from "no raw field name outside `mapping.py`" to "...outside
`mapping.py` and the two fake backends".*

**D-I1-02 - Tier C is imported at the milestone that needs it.** (answers Q2, confirms `D-I0-08`)
`cleanup.py`, `cleanup_graph.py`, `flagscan.py`, `coder.py` and `adapters/git.py` arrive in **I9**;
`adapters/github.py` and `finish_graph.py` in **I10**; `chaos.py` in **I12**. They stay in the
frozen sub-project until then. I1 therefore restructures the ~4,900 lines of tier A+B. Nothing is
deleted, and `INTEGRATION_MAP.md` §2.2 keeps the verb `defer` against each one.
*Plan deviation: §4's reuse map implies one move; it becomes four, by milestone.*

**D-I1-03 - The regression lock is two gates, not one.** (answers Q3, confirms `D-I0-07`)

- **Per commit:** `pytest -m "unit or fixtures"` - tier A+B, 286 tests, ~45 s, plus the
  Mini-Graph 1 offline tests once re-pointed in I1. Red blocks the commit.
- **Per milestone, before the checkpoint:** add the slow git/subprocess tier **and** `guardian demo
  run all` for S1-S14 in full. Red blocks the milestone.

*Plan deviation: rule 7 asks for S1-S14 green after every commit; measured at I0 the pytest slow
tier costs ~16 min, so it moves to the milestone gate. The intent - no silent regression reaches a
checkpoint - is preserved.*

**D-I1-03a - open offer, not yet taken: S1-S14 could run per commit after all.** Measured after
Q3 was answered: `guardian demo run all` runs all 14 scenarios, 60/60 checks, in **125 s** (S13
crash_safety 55.8 s dominates; nine scenarios finish under 1.5 s). The ~16 min belongs to the
*pytest* slow tier (cleanup 136 s, publish 229 s, apply_crash 122 s, cleanup_crash 376 s), which
overlaps S10-S13 in coverage. So the gate named by rule 7 is cheap and the expensive tier is the
one rule 7 does not name. A tighter gate - `pytest -m "unit or fixtures"` **plus**
`guardian demo run all` per commit, ~170 s, with only the pytest slow tier left to the milestone -
would satisfy rule 7 almost literally. **`D-I1-03` stands as the user decided it**; this is recorded
as an offer and flagged in `checkpoints/I0.md`, to be taken only if the user says so.

**D-I1-04 - `fixtures/meta.json` is imported with a fake key.** (answers Q4, confirms `D-I0-02`)
The real environment client api_key is replaced with `fs_test_FAKE_0000` on import. The I2
secret-canary test scans the SQLite store, the checkpoint DB, logs, `out/`, fixtures, git objects
and PR bodies for the real value, and any hit fails the build. The real key reaches the system only
through `guardian setup`, which the user runs in their own terminal.

**D-I1-05 - `test_scenarios.py` does not actually cover S1-S14, so the milestone gate must run the
runner.** Found while closing I0: `tests/test_scenarios.py` asserts all 14 scenarios are
*registered*, but parametrises only **6** of them (S1, S4, S5, S6, S7, S9) as "fast scenarios" -
which is why it finishes in 28 s. S2, S3, S8, S10, S11, S12, S13 and S14 are exercised only by
`guardian demo run all`, which no pytest file invokes. Consequence: the per-milestone gate in
`D-I1-03` must call `guardian demo run all` explicitly; running the pytest suite alone would leave
8 of the 14 lock scenarios unchecked. A test that asserts the parametrised list equals the
registered list (or explicitly names the excluded ones and why) is added in I1.

---

## D-M1: Mini-Graph 1 (verbatim, renumbered D-M1-01..07)

1. **Transport/client:** official `mcp` SDK 2.3.0, Streamable HTTP (`streamable_http_client` + `create_mcp_http_client(headers=...)`). Run in a private asyncio thread behind a sync gateway.
2. **Python:** `.venv` built from Python 3.13 (the default `python` on PATH is msys without pip).
3. **Layout:** package `mini1/` at repo root; `fixtures/`, `tests/`, docs at repo root (not nested).
4. **project_id -> environments:** experiment tools need `environment_api_key`, so bootstrap/discover call read-only `list_project_environments` (added to allow-list). `--environment-id` filters to one environment. API keys of environments are held in the runtime object, not in graph state.
5. **Allow-list rule:** only the 5 named read tools AND `read_only_hint == true` in tools/list; gateway also rejects names with write-style prefixes.
6. **Derived values:** metric_value = sum/n (noted in snapshot notes); control = arm named `control`; both UNVERIFIED conventions.
7. **Secrets:** `.env` is git-ignored; real keys only there.

---

## D-2B: Phase 2b (verbatim, renumbered D-2B-01..58)

1. **Project location:** `flagsmith_pahse2_dummy`, package `guardian/`, Python 3.13 venv. Real recorded B0 payloads copied from the Phase 1 project into `fixtures/real/` (untouched contract fixtures).
2. **Tool gating (slice finding #11):** `guardian/toolpolicy.py`. A call is allowed only if (annotation says read-only AND name in READ_ALLOWLIST) or (name in an explicit WRITE allow-list). Missing annotation = write.
3. **`update_experiment` is a candidate for S4** (its schema exposes `status`, `ended_at`, `rollout_decision`, `rollout_variant`) although docs say it only changes name/hypothesis. UNVERIFIED; it is on the write allow-list only so the spike can test it on a throwaway experiment. Remove if S4 says no.
4. **No tool exists** for end-experiment or delete-feature (confirmed against the 54 recorded tools). Fallbacks: Management API from the instance OpenAPI doc, else manual with read-back.
5. **Missing tools on this machine:** `gh` and `rg` not on PATH (doctor WARN). Dart is present (flutter bundle), so the Dart pack stays first.
6. **Rollout step design (from B1):** the plan's P6 (end) and P7 (shift) collapse into ONE Management API call, `experiment_complete` with `rollout_decision` (`variant` or `control`), followed by read-back and identity probe (P8). The v2 draft/update/publish sequence is the fallback (experiment already completed, or `complete` failed). Because the call is irreversible and also changes live traffic, it needs the typed phrase `END <experiment_id>`, and the plan hash covers the decision and option id. Containment (`experiment_rollout` PATCH to 0) is the reversible step 0 for rollback proposals.
7. **Management API adapter** may call only `guardian/mgmt_routes.ALLOWED`; every call needs the same approval token as MCP writes.
8. **User answers (2026-11-25):** sandbox writes in env 119158 are OK (flags and experiments); demo app is **Python + Streamlit** (changes plan A7: Python pack first with pytest, Dart pack deferred); GitHub is **fake** until B8; placeholder ceilings kept (E4 2%, E9 5%); critical metrics are payment_failure, checkout_error, login_failure. OpenRouter ids not given, so the LLM is scripted until B7.
9. **`update_experiment` removed** from the write allow-list (cannot be called with a valid body).
10. **Fixtures are redacted** (owner emails and names) in `fixtures/real/`, including the B0 files.
11. **Dummy numbers (B2).** The real payload (exp 438) shows a symmetric interval around a relative lift and `chance_to_win` ~ Phi(lift / se_lift), se_lift = r * sqrt((1-rc)/sum_c + (1-ra)/sum_a). The generator uses exactly that, reports `chance_to_win` in the metric's good direction (policy `good_direction`), and asserts lift == r-1 and sum_squares == sum. With that formula the slice table's counts cannot reach the intended verdicts, so counts changed (thresholds did not): E3 sums 380/378 (was 372/368: C's interval touched zero), E4 failures 38 vs 10 (was 25: interval crossed zero so only HARMFUL), E5 failures 42 vs 24 (was 38: win 0.075 > 0.05), E11 refund_rate 72 vs 60 on n=10000 (same identities as the primary metric).
12. **Ladder details.** (a) null results and status are checked first, both reasons recorded; (b) the collecting gate runs before the missing-inference and G5 checks, because a collecting arm legitimately has no inference; (c) the Flagsmith conversion floor applies to every occurrence metric, failure rates included (open question in checkpoint B2); (d) a winner that is not yet stable for `confirmation_cycles` is returned as INCONCLUSIVE with reason `awaiting_confirmation` and `winner_seen=True`, and the monitor counts consecutive `winner_seen` cycles (stored as `consecutive_count`); (e) `evidence_hash` covers experiment, results and exposures but not `now`; (f) `srm_unknown` is an info reason when `allow_unknown_srm` is true, a blocker otherwise; (g) `stats.evaluate` takes `allowed_statuses` (default only `running`) so P2 re-validation can accept `completed`.
13. **Priority and alert.** HIGH for SEVERE_HARM, and for HARMFUL_VARIANT when any harmed metric is critical, a failure rate, or a guardrail; otherwise NORMAL. `alert=True` when a critical metric is involved in a harm, systemic or guardrail verdict.
14. **No threshold literals in stats.py**, enforced by an AST test (only 0, 1, 2, 4, 0.5 allowed: sign, midpoint, Wilson formula).
15. **Confirmed by the user at the B2 checkpoint:** Flagsmith's 5-conversion floor stays on every occurrence metric, failure rates included. Accepted consequence: harm on a failure-rate metric is not evaluated until each arm has 5 conversions (failures).
16. **Store (B3).** Python `sqlite3`, WAL, `BEGIN IMMEDIATE` for writers, savepoints when nested. Open states for dedupe: PENDING_APPROVAL through PR_PENDING_APPROVAL except the terminal ones (list in `store/db.py`). FAILED_PREFLIGHT from the plan is recorded as `FAILED` with a reason in the audit payload.
17. **Plans name environments by id.** The gateway injects `environment_api_key` for `experiment_complete` and `experiment_rollout`; a literal key anywhere in a plan is refused (`PLAN_HAS_SECRET`).
18. **Write registry** (`gateway.WRITE_REGISTRY`) maps (backend, tool) to its required gate: A1 flag state and experiment end, A4 flag deletion, A2 worktree, A3 push and PR. `experiment_start` is deliberately absent (seed script only).
19. **Reads need read-only annotation AND the read allow-list** (`toolpolicy.may_read`); writes need a non-read annotation AND the write allow-list plus a token.
20. **Idempotent skip precedes token checks**: a step that already SUCCEEDED returns SKIPPED even if its token has expired, because nothing is written. A step left `STARTED` raises `NeedsReconcile` unless the caller passes `resume=True` after reading live state.
21. **Monitor (B4).** Statuses other than `completed` are evaluated (a `created` experiment gets its null-results reason recorded). An unchanged snapshot plus unchanged policy is not re-evaluated or re-recorded. A verdict change supersedes only a PENDING_APPROVAL proposal; later states get an audit note. Critical-metric alerts are sent at proposal creation, before the inbox entry. Notifications for notify-only verdicts are sent when the verdict changes, not every cycle.
22. **Durability setting.** `db.connect(synchronous="FULL")` is the default; tests pass `NORMAL`. WAL plus NORMAL survives process crashes but can lose the last commits on power loss, which is why production keeps FULL.
23. **Flag scan** matches the key as written plus snake, kebab, camel and Pascal forms with identifier boundaries; excluded globs mirror `cleanup.yaml` defaults.
24. **Proposal graph (B5).** Nodes: load_proposal (P1), revalidate_evidence (P2), preflight_build_plan (P3), request_approval (P4), await_decision (LangGraph `interrupt`), check_decision (P5), dry_run_preview. Checkpoints go to `CHECKPOINT_DB_PATH` (SQLite, `durability="sync"` so a hard kill resumes at the exact node). The `proposals` table stays the source of truth: every node can run twice, and a fresh run on an already approved proposal finishes the missing step instead of repeating it.
25. **Plans per candidate.** A winner proposal stores one plan per qualifying variation (`to_state_json.plans`, with `plan_hashes`). The person's choice picks one plan, and the token is bound to that plan's hash. A rollback has one plan: contain (`experiment_rollout` 0%, reversible) then `experiment_complete` with `control`, or with `variant` when another treatment is the proven safe state (DECISIONS 6).
26. **What a decision must contain (A1).** `proposal_id`, `gate`, `decision` (approve, reject, defer), `actor` as `human:<name>`, the `evidence_hash` it was shown, the `plan_hash` of the chosen plan, `chosen_variation` when several qualify, and the typed phrase `END <experiment_id>` for an approval. Anything else is not accepted: the proposal stays pending, nothing is recorded as approved, and the person is asked again (3 tries).
27. **Re-validation twice.** P2 re-reads the evidence before anybody is asked: a changed verdict (or a changed candidate set or safe state) supersedes the proposal and nobody is asked. Same verdict with new numbers refreshes `evidence_hash` so the person sees the current numbers. P5 re-reads once more after the answer: if the verdict moved while the request was open, the approval is voided (`APPROVAL_VOIDED`, proposal SUPERSEDED, no token). Numbers that moved inside the same verdict do not void it; the token is bound to the evidence the person actually saw.
28. **Token handling.** Minted only in `proposal_graph._issue_token` (grep test), kept in `Runtime.scratch`, never in graph state, checkpoints or the database (only the sha256). A process that resumes after the commit re-issues a token from the recorded approval (`TOKEN_REISSUED` audit event) and the plan hash must still match.
29. **Pre-flight (B5 subset).** Environment allowed, experiment `running`, feature matches, `experiment_rollout` complete, every variation named in the plan has a labelled multivariate option. A `completed` experiment fails pre-flight until the v2 fallback sequence is built (B6). The foreign-override check (S9 in B1) needs `list_feature_segments`, which the fixtures do not serve; it comes with the sandbox work in B6.
30. **Dry-run preview.** In dry-run, after an approval the graph sends each plan step through `gateway.write` so the token, plan hash, environment and registry checks all run; the gateway returns DRY_RUN and writes nothing. Live execution is B6.
31. **Live mode (B6) runs P6 to P9 in the proposal graph:** `apply_plan` (re-validates once more, then runs the approved plan step by step; P6 and P7 are one node because `experiment_complete` also serves the target), `read_back` (P8), `probe_verify` (P9). State path: APPROVED, SHIFTING, APPLIED, VERIFIED, with PARTIAL or FAILED on trouble. A run stops at the first failed step (I8); a plan whose first step fails is FAILED (nothing changed, a new proposal is needed), one that failed after a success is PARTIAL (`guardian review` retries the rest without repeating done steps).
32. **A call that answered an error may still have taken effect.** Before declaring a step failed the executor reads live state; if the effect is there the step is recorded as reconciled (`STEP_RECONCILED`) and the plan goes on. The same read decides a step left `STARTED` by a crash (`NeedsReconcile`): effect present, record it; absent, run it once with `resume=True`. v2 draft steps are never reconciled by reading; they are safe to repeat (a stale draft is harmless).
33. **v2 fallback plan** (experiment already `completed`, or sandbox): create draft, update state, publish. Ids that exist only at run time are placeholders (`${version_uuid}`, `${state_id}`, `${enabled}`, `${feature_state_value}`, `${mv_id.<option id>}`) filled from reads and from the audit log (`STEP_BINDING`); allocations (100 for the target, 0 for the rest) are in the approved plan. A failed update stops the plan before publish (B1 S6).
34. **Old approvals are not reused.** A resumed or retried apply may re-issue a token from the recorded approval only while it is younger than `approval_ttl_minutes`; after that the outcome is `approval_expired` and nothing more is written.
35. **Fake flag store** (`adapters/flagstore.py`): models a running experiment as an override that outranks the base state, `complete` as end plus serve-to-all, `rollout` needing the full body, v2 drafts. It persists to `.guardian/fake_flagstore.json` so separate commands share one world, counts effective calls per tool (used by the crash tests), and supports faults: error, error after the effect, silent no-op. It is what `GUARDIAN_MODE=live` with `FLAG_BACKEND=fake` (default) writes to.
36. **Sandbox** (`FLAG_BACKEND=sandbox`): the experiment stays simulated (fake store), the flag is real. The plan gets the v2 steps after the end step (`Runtime.shift_v2`). Plans keep the dummy ids; `adapters/sandbox.py` translates feature and option ids to the real throwaway flag on the way out and back on the way in, so the plan hash is the same one the person approved. Defence in depth on top of the gateway: only environment 119158, only mapped `guardian_demo_*` flags, anything mentioning Production refused. The probe is the client-SDK endpoint with `FLAGSMITH_CLIENT_ENV_KEY` and retries up to 8 times (a real flag can take seconds to change). Seeding and teardown are CLI commands run by a person (`guardian sandbox seed|status|teardown`), never by a graph.
37. **Not exercised against Flagsmith:** the sandbox adapters are tested against a stub of the real server (different ids, so translation is checked both ways) and against the recorded B1 shapes. `McpClient` (transport) and `EdgeProber._http` have no test; the live run is the B6 human checkpoint.
38. **Cleanup graph (B7)** `guardian/cleanup_graph.py`, started with `guardian cleanup <proposal_id>` on a VERIFIED proposal: references, gate A2, local working copy, baseline, model edits, validation, verification, local commit, gate A3 (PR approval with the diff). Push and PR are B8, so the run ends at `PR_PENDING_APPROVAL` with a recorded A3 approval bound to the hash of the exact diff shown.
39. **Gate step numbers are disjoint.** The gateway makes a step idempotent by `proposal_id:step_no`; the A1 rollout already used steps 1..n, so A2's first step was silently skipped as "already done" (found by the first S10 run). A2 uses steps 101 and 102, A3 uses 201 and 202.
40. **The model only proposes search/replace edits** (`{path, old, new}`, `old` must occur exactly once). Plain code (`cleanup.validate`) refuses: a file with no reference or an excluded path (`out_of_locality`), an edit further than `window_lines` (15) from any reference, a change to another flag's SDK read (`touches_other_flag`), any change to a line matching `keep_patterns` such as the conversion call (`keep_pattern_changed`), secrets in added text (`secret_in_diff`), a Python file that no longer parses (`syntax_error`), code that still reads the flag or its alias constant (`residual_reference`), too many changed lines, no change. The model gets the problems back and 3 tries; a refused diff is never written anywhere.
41. **Residual mentions** in comments and docs are reported in the PR text and the A3 request, never edited and never a failure. Constants that hold the key (`CHECKOUT_CTA_FLAG = "checkout_cta"`) are found automatically and their uses count as references. A flag with a longer name (`checkout_cta_v2`) is never a match.
42. **Verification is judged against a baseline** run in the same working copy before any edit: lint and build must not regress, no test that passed may fail, and tests must not vanish. A red baseline is allowed to stay red only with the same failures. Red after cleanup means FAILED, no PR is offered, and the working copy is kept.
43. **Safety around git.** The target must be a git top level of its own (a folder inside the guardian repository is refused), clean, and working copies live only under `WORKTREE_ROOT`; branches start with `guardian/`; the base is a full commit id. `guardian demo init-repo` makes a throwaway repository from `fixtures/demo_app`. `core.autocrlf` is off there so files stay byte for byte.
44. **A crash can leave a half-written diff in our own working copy.** The next run resets it to the base commit before asking for edits again (`WORKTREE_RESET` audit event); a job whose edits are already recorded is not edited twice.
45. **The real model** (`OpenRouterCoder`) is written and tested with a stub transport only. It refuses to run without `LLM_MODEL_CODER`, `OPENROUTER_API_KEY` and `ALLOW_SOURCE_TO_LLM=1` (open question 5: whether source may be sent to the provider is not answered), and sends only files that contain a reference.
46. **After A3 the cleanup graph pushes and opens the PR** (`push_branch`, `open_pr`, `verify_pr`), then ends at `PR_RAISED`. It never merges: the GitHub port has no merge call (a test greps for it), `--force` appears nowhere in the code, and only `guardian/` branches can be pushed or opened as PRs. Step numbers 201 (push) and 202 (PR) belong to A3.
47. **The head sha is verified, not assumed.** The push asks the remote what it holds (`ls-remote`) and fails if it is not the approved commit; the local branch must also still be at that commit. After the PR is created GitHub is asked for the PR's head: a mismatch is an alert and the proposal stays `PR_PENDING_APPROVAL` (`PR_HEAD_MISMATCH`), never `PR_RAISED`.
48. **GitHub access.** `GITHUB_MODE=real` uses the REST API with a fine-grained token in `.env` (no `gh` needed). The token is sent only as the Authorization header (API) or in the environment of the child `git` process (push, fetch): it is in no URL, argument, error text, plan, log or database row; the redactor also learns its base64 form. `GITHUB_MODE=fake` (default) pushes to a local bare repository with real git, keeps PRs in a JSON file and records the `gh` command it would have run.
49. **Seeding the base branch** (`guardian github seed-base`): a PR needs the base to share history with the branch, so the demo repo's `main` is pushed once to an empty remote with a normal push. If the remote already has `main` at another commit it is left alone and the command says so.
50. **Finish (A4)** (`guardian finish <id>`, `finish_graph.py`): refuses until the PR is merged (by a person), then fetches the merged base branch and scans it: any code that still reads the flag (or its alias) means the flag stays. Otherwise gate A4 with a typed `DELETE <flag>` and a warning that evaluation data goes with the flag. Deletion uses the verified route (`DELETE /projects/{p}/features/{id}/`) and is confirmed by listing the project's features; a call that succeeded while the flag is still listed is `delete_unconfirmed`, not done. A step that crashed mid-call is settled by that same list.
51. **Flag deletion backends.** Fake: the fake store. Sandbox: `SandboxMgmtBackend` deletes only a mapped flag whose name starts with `guardian_demo_` in the sandbox project, translating the dummy id; experiment routes stay on the fake store. The real throwaway flag is deleted only after you run `guardian sandbox seed` yourself.
52. **A bug the first publish test caught:** an early return from `request_a3` (GitHub not configured) was not routed to the end of the graph, so the graph went on to ask for an approval with an empty request. Every node that can set an outcome now has a conditional edge.
53. **Scenario runner** (`guardian demo run <S1..S14|name|all> [--interactive]`, `guardian/scenarios.py`): each scenario gets a private world in `.guardian/demo/<scenario>/` with every path inside it, drives the real graphs through the same gateway, and checks its own pass condition. The runner clears Flagsmith, GitHub and model keys from the environment, forces the fake adapters, sets its own throwaway approval secret and ignores `.env` (`GUARDIAN_NO_DOTENV`), so it needs no setup and cannot reach a real service. Decisions are scripted with the same ApprovalDecision JSON a person produces (no bypass); `--interactive` hands the prompts to you. S13 does its `kill -9` through the real command line in separate processes.
54. **Chaos run** (`guardian demo chaos --runs N --seed S`, `guardian/chaos.py`): a random experiment and a random fault (failing call, response lost after the effect, silent no-op, process death before or after a write, kill switch, lying probe, expired approval on retry), resumed the way a person would (run `review` again), then eight invariants. The harness records whether each fault really fired, and a test breaks the world on purpose to prove each invariant notices.
55. **Bug found by the chaos run:** a retry after the approval had expired moved the proposal from PARTIAL to SHIFTING before noticing the token was too old, leaving it in SHIFTING with no alert. The token is now obtained before any state change; a proposal that died mid-apply and then finds its approval expired goes to PARTIAL or FAILED (never left half way) and the person is alerted.
56. **A silent no-op stays PARTIAL on retry** by design: the step is recorded as done, read-back fails again, the alert repeats. The system will not guess that a "successful" call lied and repeat it; a person decides. Likewise a first step that fails with nothing changed ends the proposal as FAILED (the monitor proposes again, and a new approval is needed): there is no automatic retry of writes, only of reads.
57. **Windows file locks:** the checkpoint connection is now closed when a graph run ends, otherwise the file could not be replaced or deleted while the process lived.
58. **Packaging:** `requirements.txt` pins the direct dependencies the tests were run with; `README.md` has only commands that exist (a test checks every `guardian ...` in it against the CLI usage and every scenario against the runner).

---

## D-I1: decisions taken while building I1

**D-I1-06 - Tier C is copied in unrestructured, because `app.py` imports it at module level.**
`D-I1-02` deferred tier C to I9/I10/I12. The import graph does not allow deferring the *files*:
`app.py` - the runtime wiring at the heart of tier B - imports `adapters.git`, `adapters.github` and
`coder` at module top level, and scenarios S10-S13 of the regression lock drive `cleanup_graph` and
`finish_graph` through `review.py`. Leaving the files out would mean stubbing `app.py` and losing 4
of the 14 lock scenarios in I1, which is the opposite of what the deferral was for. **Resolution:**
every tier C file is copied in at its existing flat path and left byte-for-byte alone; what is
deferred is its *restructure into the section 5 layout and its refactor*, which happens at I9
(`cleanup.py`, `cleanup_graph.py`, `flagscan.py`, `coder.py`, `adapters/git.py`), I10
(`adapters/github.py`, `finish_graph.py`) and I12 (`chaos.py`). The intent of `D-I1-02` is kept -
I1 restructures only tier A+B - and the lock stays whole. `review.py` and `cli.py` reach tier C
through function-level imports already, so only `app.py` is a hard edge.

**D-I1-07 - The slow tier runs at `-n 8`, and the reason is langgraph's import cost.** Measured on
this machine, in a fresh interpreter: `import langgraph.graph` is **2,743 ms**, against 236 ms for
pydantic, 216 ms for yaml, 145 ms for rich and 200 ms for the bare interpreter. `guardian.app`
costs 2,716 ms, essentially all of it langgraph. Meanwhile a `git worktree add` plus `remove` is
~0 ms and the demo app's own test run is 0.02 s. So the slow tier is not slow because of git, the
tests, or the product code: it is ~2.7 s of import tax per spawned process, and the crash-safety
tests spawn processes deliberately (`kill -9` through the real command line is the point of S13).
`guardian.cli` is only 187 ms because the CLI already dispatches to graphs lazily - that design is
correct and is left alone.
**Resolution:** parallelise rather than contort the code. `pytest-xdist` at `-n 8` takes the slow
tier from **920 s to 296 s**, all green. `-n 16` on 16 cores is *slower* than `-n 8`, because each
worker spawns its own subprocesses and oversubscribes; `-n 8` is therefore pinned in `pytest.ini`
and the README, with the measurement recorded so nobody "optimises" it to `-n 16` later. No
product code was changed to achieve this.

**D-I1-08 - Marks are assigned centrally, and an unlisted test file is an error.** Rather than a
decorator on every test in 20 files, `tests/conftest.py` holds a `MARKS` table from file name to
mark and applies it in `pytest_collection_modifyitems`. A file listed in no set raises
`pytest.UsageError`, so a new test file cannot silently escape the regression gate. This paid for
itself immediately: it caught `tests/test_proposal_crash.py`, which the I0 baseline had **missed**
entirely - it appears in no I0 timing table, so the I0 figure of "406 tests" was 22 tests short.
`tests/test_sandbox.py` is marked `fixtures`, not `sandbox`, because the sandbox adapters are tested
against a stub of the real server (`D-2B-37`) and need no credentials; the `sandbox` and `live` sets
are deliberately empty until I4 and I6.

**D-I1-09 - Two INTEGRATION_MAP verbs were wrong, found by reading the modules before moving
them.** Both were written at I0 from the module *names*; reading the code reversed them.
`guardian/verdicts.py` holds no verdict types - it is the renderer behind `guardian verdicts` and
`verdicts-detail` (`dummy_steps`, `real_evidence`, `table`, `render`, `detail`), a view over
`stats`. Folding it into `stats.py` as the map said would put presentation inside the decision
engine, which rule 3 keeps clean, so it is retargeted at `report.py` in I3 and left alone in I1.
`guardian/shapes.py` holds no data models either: `shape()` and `diff()` reduce a payload to its key
structure for the contract and drift checks (`doctor --live --check-drift`). Merging it into
`models.py` would mix "our types" with "the shape of their payloads", so it keeps its own module and
`models.py` is built from Mini-Graph 1's `state.py` alone. Lesson for the remaining milestones:
read the module before trusting a verb in the map, which is what I0 said in the first place ("where
the code differs, the code is the truth").

**D-I1-10 - The slow tier runs at `-n 4 --dist loadfile`, not `-n 8`.** `D-I1-07` measured `-n 8`
at 296 s over 108 tests, green - but that run did not include `tests/test_proposal_crash.py`, which
`D-I1-08` then revealed had been missed. With all six slow files (126 tests), `-n 8` failed:
`test_apply_crash.py::test_kill_at_every_boundary_then_resume_live[request_approval:after]` died on
`TimeoutExpired`. It is **not** a logic failure - run alone, that test's 18 cases pass in 185 s. It
is contention: both crash files spawn child processes with a hard `timeout=120`, so eight workers
each spawning children oversubscribe the box and a child misses its 120 s window.
**Resolution:** fewer workers and file-level grouping (`-n 4 --dist loadfile`), so the two heavy
crash files each own a worker and the concurrent child count stays near the core count. The
alternative - raising the test's 120 s timeout - would be editing a regression test to make it pass,
which rule 7 forbids without justification, and would hide real slowness. No test was changed.

**D-I1-11 - One regression test was edited by the I1 restructure, and here is why.** Rule 7 forbids
editing a regression test to make it pass without recording the reason, so:
`tests/test_proposal.py::test_only_the_decision_path_mints_tokens` is the grep that enforces
`D-2B-28` - approval tokens are minted **only** in the proposal graph's `_issue_token`, nowhere
else. It asserts a hard-coded set of file names, `{"approvals.py", "proposal_graph.py"}`, and then
re-reads `proposal_graph.py` by path. I1 renamed that module to `graphs/proposal.py`, so the test
failed on the name, not on the rule.
Changed to `{"approvals.py", "proposal.py"}` and `root / "graphs" / "proposal.py"`. **The rule it
enforces is untouched:** still exactly two files may call `mint(`, still exactly one
`approvals.mint(` call and four `_issue_token(` references inside the graph. Nothing was loosened -
no wildcard, no removed assertion, no skip. It was the only test the restructure required a change
to; the other 297 fast-gate tests passed unmodified, which is the evidence for I1's "no behaviour
change".

**D-I1-12 - The `mapping.py` / `stats.py` boundary moves to I3, not I1.** `D-I1-01` (the user's Q1
answer) settled *how* X2 is satisfied: `stats.py` takes the evidence snapshot, the two fake backends
are exempt. `D-I0-04` had pencilled the work into I1. Doing it in I1 means writing a mapping layer
with **no caller**: its only consumer is `McpResultsSource`, which is built in I3, so the shape of
the evidence snapshot would be guessed now and rewritten in I3 - two risky edits to the decision
engine instead of one, and the first of them unverifiable because nothing reads it. The plan's own
I1 definition does not ask for it either; it asks for one repo, one package, one lock file, the
tests marked, and both suites green. **Resolution:** `mapping.py` and the `stats.py` signature
change land in I3 together with the live read path and the X2 grep test, under `D-I1-01`'s rules
unchanged. Nothing about the user's decision is altered - only when it is executed. I1 keeps
`stats.py` byte-for-byte, which is also what makes its 52 tests meaningful as a no-behaviour-change
check.

**D-I1-13 - The tests moved into `tests/{unit,fixtures,sandbox,live}/`, and the slow files live
under `fixtures/`.** Plan section 5 asks for those four directories and I1 asks for the tests to be
moved into them. There is no `slow/` directory in the plan, and the slow files are fixture-world
tests that need no credentials - they are slow, not differently-scoped - so they sit in
`tests/fixtures/` and carry the `slow` mark. `sandbox/` and `live/` are created empty, with the
first real occupants arriving at I4 and I6. The move re-ran the same trap as the restructure: 11 of
the moved files computed `ROOT` as `__file__.parent.parent` and needed a third `.parent`, and
`test_publish.py` imports fixtures from `tests.test_cleanup` and `tests.test_sandbox`, which had to
become `tests.fixtures.*`. Mini-Graph 1's two test files came out of `_import/` as
`tests/unit/test_mini1_gateway.py` and `tests/fixtures/test_mini1_discovery.py`, re-pointed at the
redacted `fixtures/real/`; they pass there, which incidentally proves the I0 redaction did not
disturb the read path. Their `master_key` fixture was ported **without** Mini-Graph 1's
`load_dotenv('.env')` call, because rule 6 forbids this build reading `.env`; it now reads the
environment only and skips when the variable is unset (the 2 skips in the fast gate).

**D-I1-14 - When each test gate actually runs. The heavy tier is opt-in, not routine.** The user
stopped I1 to say that too much time and token budget was going on long test runs, and they were
right: the slow tier was run five times during I1 (serial, `-n 8`, `-n 16`, `-n 4 --dist loadfile`,
and once more after the restructure) when two of those runs were tuning experiments and one was
redundant. `D-I1-03` said *what* each gate contains; it did not say when to reach for it. This does.

| Gate | Cost | Run it |
| --- | --- | --- |
| `pytest -m "unit or fixtures"` | ~50 s | **The default.** Whenever code changed. This is "did I break it" |
| A single file, or `-k <expr>` | seconds | **While chasing one failure.** Never the whole tier to diagnose one test |
| `guardian demo run all` | ~3 min | When graph or CLI **wiring** changed, and once before a checkpoint. It is the real S1-S14 lock (`D-I1-05`) |
| `pytest -m slow -n 8 --dist loadfile` | ~16 min | **Only before a HUMAN CHECKPOINT, and only if that milestone touched what it covers** - the cleanup, git, GitHub, finish or crash-resume paths |
| bare `pytest` | ~16 min+ | **Never.** It is the whole 428 with no selection |

Rules that follow from it:
1. **Do not re-run the heavy tier to confirm a result it already gave.** If the fast gate and
   `demo run all` are green and the change was an import rewrite or a file move, that is the
   evidence; say so and move on.
2. **Never run the heavy tier twice to tune parallelism.** `-n 8 --dist loadfile` is settled
   (`D-I1-07`, `D-I1-10`); revisit it only at I12 if it actually hurts.
3. **A tuning experiment is not verification.** Separate the two and do not pay for both.
4. Background a long run only when there is real work to do meanwhile that does not touch
   `guardian/` - otherwise the run is invalidated by the edits and the time is wasted twice.

**Applied to I1 immediately:** the slow pytest tier is **not** re-run for I1. I1 has no human
checkpoint, and I1's DoD is the fast gate plus S1-S14, both green. I1's only changes to the code the
slow tier covers were mechanical import rewrites in the tier C files, and those same paths are
exercised end to end by `demo run all`, where S10-S13 (cleanup, red tests, flag deletion, `kill -9`
crash safety) all passed **after** the restructure. The last full slow-tier green was 126 passed at
`-n 4 --dist loadfile` before the restructure. That gap is recorded in `checkpoints/I1.md` rather
than papered over, and the tier runs at the I2 checkpoint, which is the next one.

**D-I1-15 - Docs stay terse.** User instruction: too much budget was going into the I0/I1 write-ups
instead of code. Write only what the next milestone needs to resume - short checkpoint files,
one-or-two-sentence decisions, no deviation tables or prose retelling of the diff. Plan rules 9 and
10 still hold; this narrows how much goes in them. Anything not done or not verified is still stated
plainly at a human checkpoint.

## D-I2: plan section 11 answers (user, 2026-11-26)

**D-I2-01.** Q1 was already settled at I0 (Phase 2b is the base; both sub-projects frozen). The rest:

| Q | Answer | Effect |
| --- | --- | --- |
| Q2 target repo | Demo app now, **real repo later** | `cleanup.yaml` targets `fixtures/demo_app` (Python pack); push to a throwaway sandbox GitHub repo. Switch to a real repo planned at I9/I10 if time allows, not dropped |
| Q3 environments | **Development 119158 only** | `allowed_environments: [119158]`. Production 119157 refused by id *and* `prod_name_markers`. The typed `PROD <env>` path is built but never exercised |
| Q4 I4 spikes | **Yes to both** | Build `guardian sim` (client key only); the user creates two `guardian_demo_*` experiments in the UI, one A/A and one with a deliberately bad variant on a decrease metric. S3 gets settled with evidence |
| Q5 ceilings/criticality | **Placeholders until I5** | Stay `UNCONFIRMED` in `policy.yaml`; approved at the I5 checkpoint against a live verdict table |
| Q6 LLM | **Scripted, no LLM** | Narrator uses templates, cleanup is report-only. No OpenRouter key, no `llm_for_code` consent. Wizard step 8 is skippable; `guardian setup --only llm` enables it later |
| Q7 channels | **Terminal now, web at I11** | `CliChannel` only; `WebChannel` at I11. **Slack dropped** (plan section 10 "can follow after submission") |

Consequences for I2: wizard step 8 (OpenRouter) and step 10 (Slack) are skip paths that must disable
only their own features; step 3 unticks every production-named environment; step 7 suggests the
Python pack from `pubspec.yaml`-style detection on `fixtures/demo_app`. `gh` is absent (V10), so
step 6 takes a fine-grained token, and the sandbox repo `owner/name` is asked for there.

## D-I2: built during I2

**D-I2-02 - Config is a default provider, never an override.** `guardian.yaml` supplies defaults;
`os.environ` still wins. 2b reads the environment everywhere and the scenario runner clears it and
forces the fake adapters (D-2B-53), so an overriding config would silently change the regression
lock. A missing `guardian.yaml` means the `demo` profile with Phase 2b's exact values, so the suite
runs on a bare checkout with no credentials.

**D-I2-03 - Step 9 drafts `policy.draft.yaml`, it does not touch `policy.yaml`.** The user chose to
keep the metric placeholders until I5 (Q5), and `policy.yaml` is load-bearing for 52 stats tests.
The wizard writes a separate draft with every value marked `UNCONFIRMED`; I5 merges it.

**D-I2-04 - `doctor` no longer calls `load_dotenv`.** It used to load `.env` to report whether keys
were set. Rule 6 says this build does not read `.env`, so presence is now reported through
`SecretStore`, by name and last 4 characters only. A tracked `.env` or a `.gitignore` that misses
it are **hard** failures, not warnings - they are the one unrecoverable mistake.

**D-I2-05 - Hard-coded ids now have one source.** `DEMO_FLAG_PREFIX`, `PRODUCTION_ENV_ID` and
`DEMO_PROJECT_ID` live in `setup/config.py`; `adapters/sandbox.py`, `chaos.py` and `scenarios.py`
import them instead of repeating literals. Values are unchanged, so `demo` behaves identically.

**D-I2-06 - Setup validation uses 2b's `McpClient` for now.** `setup/probes.py` is the only place
that touches the network. Mini-Graph 1's proven transport replaces it in I3 when it lands in
`gateway/mcp_client.py`; that is a one-import change, and `D-I0-06` still has the 2b client dropped.

**D-I2-07 - Two bugs the new tests caught, worth recording because both were silent.** The broker
called `audit.append(conn, event=..., experiment_id=...)`, but the real signature is
`append(conn, event_type, actor, *, payload=...)` and the table is `audit_events` - so every
fail-closed skip would have thrown inside its own `except Exception: pass` and been audited
nowhere. And `Broker._notify` passed a string where channels take a `Message`, so no notification
would have reached the person. Both only surfaced because the tests assert on the audit row and the
transcript rather than on the exception alone.

**D-I2-08 - `CliChannel.confirm` defaults to NO, and the fake now mirrors it.** Found while
re-reading the prompts before the user ran the wizard: `confirm` passed `default=True` to rich, so a
bare Enter at "Allow writes to Production?" would have **allowed production**, and at "Add the Slack
channel? (off by default)" would have **added Slack** - the opposite of what plan section 7 requires
("unticked by default", "off by default"). The W4 test passed anyway because
`ScriptedSetupChannel.confirm` returned `False` whenever its queue was empty: **the fake was kinder
than reality**, which is precisely how this class of bug survives a green suite. Fixed both ways -
the real channel defaults to `False` and takes an explicit `default=True` for opt-out prompts, and
the fake now returns the *default* rather than a hard `False`. Three tests added: the real channel
declines on a bare Enter, and production and Slack both stay off when the person just presses Enter.

**D-I2-09 - Parallelism buys nothing on the full slow tier; the gate is `-n 4 --dist loadfile`.**
At the I2 checkpoint the tier failed at `-n 8 --dist loadfile`:
`test_proposal_crash.py::test_kill_at_every_boundary_then_resume[await_decision:before]` died with
`PermissionError: [WinError 5] Access is denied` from `CreateProcess` - Windows refusing to spawn a
process under load. Not a logic failure: run alone, that test's 14 cases pass in 144 s.

**This corrects `D-I1-07` and `D-I1-10`.** The "920 s serial -> 296 s at -n 8" figure was measured
over **five** files (108 tests), before `D-I1-08` revealed that `test_proposal_crash.py` had been
missed. With all six files (126 tests) the honest numbers are: `-n 4 --dist loadfile` **989 s,
green**; `-n 8 --dist loadfile` 468 s but **flaky**; `-n 16` slower still. Since the contended
resource *is* process creation, and the tier exists to spawn processes, extra workers compete for
exactly what the tests need. So the tier costs roughly **16 minutes whatever the worker count**,
and the speedup I claimed earlier does not hold.

Pinned: `-m slow -n 4 --dist loadfile`, the only fully green parallel configuration. This makes the
user's instruction (`D-I1-14`) sharper rather than weaker - the heavy tier is expensive full stop,
so run it only before a human checkpoint, and never to re-confirm the cheap gates.

**D-I2-10 - Two bugs found by running `doctor` against the user's real `guardian setup` output.**
Neither was reachable from the fixture tests, which is the point of the checkpoint.

1. **`env_file_not_world_readable` could never pass on Windows.** `harden()` called `os.chmod`,
   which on NTFS only toggles the read-only bit, and `stat().st_mode` reports the group/other read
   bits regardless. So a **hard-fail** check was permanently red and would have blocked `doctor`
   forever. Fixed properly rather than downgraded: on Windows `harden()` now runs
   `icacls <path> /inheritance:r /grant:r <user>:F`, and `is_world_readable()` reads the real ACL
   with `icacls` instead of a meaningless mode. Running it restricted the user's actual `.env`,
   which `chmod` never had.
2. **`secrets_present` asked "is ANY secret set".** The user's `sandbox` profile, carrying only the
   generated `APPROVAL_HMAC_SECRET`, therefore passed - while its adapters resolve to
   `results=mcp, flags=sandbox` and it cannot read anything at all. Now `config.required_secrets()`
   derives the needed set from the **resolved adapters** and `doctor` names exactly what is
   missing. `demo` requires none, so the I2 DoD still holds: the scenario runner brings its own
   throwaway approval secret and ignores `.env` (`D-2B-53`), and a missing approval secret is still
   WARNed about separately.

**D-I2-11 - Step 3 never passed the key, so no target could ever be picked.** Found in the user's
real `--only flagsmith` run: `targets: ProbeError: no Flagsmith key given`. Steps 3 and 9 called
`self.p.mcp_call(tool, args)` with two arguments, but the real caller (`probes.mcp_caller`) takes
the credential as a third and raises without it. Only step 2 passed it, so organisation, project
and environment selection were unreachable in real use - `guardian.yaml` kept `organisation_id:
null` and `target_environments: []`, and step 9 could not list experiments either.
Fixed with one keyed helper, `Wizard._mcp`, used by every MCP call after step 2; it takes the key
from the step-2 value or, for a later `--only` run, from the store.

**The same root cause as `D-I2-08`, and worth naming as a pattern: the fake was more forgiving than
the real caller.** `good_mcp` had `key: str | None = None` and only rejected a *wrong* key, so
every step-3 test passed against a missing one. It now raises without a key, exactly as
`probes.mcp_caller` does - which immediately turned three W4 tests red, because they had been
calling step 3 with no key at all and silently proving nothing. Rule for the rest of the build:
**a test double must fail wherever the real thing fails**, and the cheapest way to get that is to
mirror its signature, including which arguments are mandatory.

**D-I2-12 - The wizard must not inherit demo's ids.** The user's `guardian.yaml` came out of the
first run with `profile: sandbox` but `project_id: 55611` and `sandbox_environment: 119158`, which
**no live call had confirmed**: `cli._setup` loaded the config, got `demo_config()` because no file
existed, and the wizard then mutated it. Plan section 6 says every id is filled from a live list and
never typed from memory. These two happen to be *correct* on this machine, which makes it worse -
the file looks verified and is not. Fixed twice over: `config.load(for_setup=True)` returns an empty
`Config` for the wizard (the normal path still returns `demo_config()`, so the regression lock is
untouched), and `step1_profile` clears any demo-derived ids when the chosen profile is not `demo`.

**D-I2-13 - `FLAGSMITH_CLIENT_ENV_KEY` is the CLIENT-side key, and a server-side one is now
rejected on shape.** The user asked which kind to supply; checking the recorded
`list_project_environments` payload settles it: one key field, `api_key`, 22 characters with no
prefix, and it is the same value every experiment tool takes as `environment_api_key` (B0 Q1). No
server-side key appears in the payload at all. The user had in fact entered a `ser.`-prefixed
server-side key, and it **passed setup** - the identities endpoint accepts both kinds, so the probe
returned 7 flags and looked correct - but it would have failed `list_experiments` in I3, and it is
over-privileged: the client-side key is safe to expose, a server-side key is not.
`validators.client_env_key` now rejects a `ser.` prefix before making any call, with a message
naming where to find the right one; step 4 already prefers the live payload's `api_key`, which is
correct by construction, so a working step 3 is what prevents this in the first place. Recorded in
`SPIKE_FINDINGS.md` as a fact about Flagsmith, not just a decision.

**D-I2-14 - `SecretStore.set` updates `os.environ`, because `get` reads it first.** The user's second
run reported `client_key: ok ... (********4NLy)` and then, four lines later,
`FLAGSMITH_CLIENT_ENV_KEY = ********eEDj` - two different values for **the same secret name** in one
run (not the API key versus the client key; those are separate entries and both were shown). Cause:
`cli.py` calls `load_dotenv`, so the **old** `.env` value was already in `os.environ`, and
`SecretStore.get` reads the environment before the file. The summary was the visible symptom; the
real risk is that any adapter built after a `--rotate` would have kept using the old secret for the
rest of the process. `set()` now also writes `os.environ[name]`. That required an autouse fixture in
the setup tests, since a fake key would otherwise leak into the next test through the process
environment and make "no key exists anywhere" assertions order-dependent.

**D-I2-15 - The broker is now wired into the runtime, which it was not before.** `section 7.2` says
adapters call `broker.require` when they are built; until this commit `app.build_runtime` still read
every secret straight from `os.environ` with a `""` default, so the fail-closed path existed and was
unit-tested but **nothing in the real runtime used it**. Now one `Broker` is built per runtime and:
`FLAGSMITH_API_KEY` and `FLAGSMITH_CLIENT_ENV_KEY` are `require`d by the sandbox adapters and the
identity probe (a missing one fails closed with an audited skip and the remedy named, instead of
silently constructing a client with an empty key); `GITHUB_TOKEN` is `require`d for a real GitHub and
`optional` for the git credential forms; the redactor is fed **by the broker** rather than by a list
built in `app.py`, so every value handed to an adapter is scrubbed by value. The broker reads
`os.environ` first, so the scenario runner's cleared environment and a plain shell export behave
exactly as before - verified: fast gate 366 green and S1-S14 14/14 after the change.

## D-I3: built during I3 (PARTIAL - see checkpoints/I2.md and PROGRESS.md)

**D-I3-01 - The transport was adapted, not moved.** Mini-Graph 1's `ToolResult` is
`(is_error, data, text, raw)`; this package's is `(ok, data, text, code)` with a mapped error code.
`gateway/mcp_client.py` converts, keeps Mini-Graph 1's one long-lived session on a private asyncio
thread (Phase 2b opened one per call), and scrubs error text. 2b's untested
`adapters/mcp_client.py` is deleted (`D-I0-06`); `setup/probes.py` and `app.py` now use the new one.

**D-I3-02 - `evidence_hash` still hashes the RAW evidence.** `D-I1-01` described "a signature
change at its boundary" for `stats.evaluate`. Its signature is unchanged instead: it still takes the
evidence dict and builds the snapshot internally. Reason - the hash is computed over that dict and
approval tokens are bound to it (`D-2B-26`, `D-2B-28`), so changing the input would invalidate every
stored hash and every recorded approval. X2 is about field-name locality, which this achieves in
full; the signature was never the point.

**D-I3-03 - `stats.py` now reads the snapshot.** Nine edits moved the verdict ladder off raw keys:
status, null-results, as-of, the metric loop, SRM, G4 excluded identities, the collecting gate, the
per-treatment rows and the row dict. `normalise` takes four numbers instead of a raw inference dict.
Verdict logic is untouched and all **52 stats tests pass unmodified**.

**D-I3-04 - X2 is narrowed to what is checkable, and the first version of the test was wrong.**
"No raw field name outside `mapping.py`" cannot be tested literally: our verdict rows deliberately
reuse Flagsmith's words (`lift`, `ci_low`, `chance_to_win`, `metric_name`), so a name-based check
has false positives in `messages.py`/`verdicts.py`/`report.py` which merely read our own rows; and
`mapping.py` reads payloads through `K_* = "..."` constants, so a literal-based check found almost
nothing there - which the vacuity guard caught on the first attempt. The rule is therefore: keys
that appear **only** in payloads (`variants`, `inference`, `metric_id`, `expected_direction`,
`aggregation`, `srm_p_value`, `sum_squares`, `new_identities`, `excluded_identities`, ...) may be
read in `mapping.py` alone, checked by AST so a read is distinguished from a label. Two exemption
lists, both asserted: server-imitating modules (the user's Q1 ruling) and write-path modules that
construct requests.

**D-I3-05 - A silent envelope mismatch, caught by 47 failing tests.** The live tools return the
OUTER envelope `{"results": {as_of, payload}}` (B0 Q4), but Phase 2b's store keeps the INNER block
directly as `evidence["results"]`. Mini-Graph 1's mapping assumed the outer form, so every metric
simply vanished - no error, just an empty snapshot and a DATA_UNTRUSTED verdict. `mapping._block`
now unwraps one level when present and otherwise takes the dict as already unwrapped, and
distinguishes "key present but null" ("not computed yet", B0 Q6) from "already the inner block".

**D-I3-06 - `_import/` is deleted, and two Mini-Graph 1 test files went with it (X3).** Both
imported the `mini1` package. Their coverage was re-pointed rather than dropped:
`tests/unit/test_mapping.py` (the mapping cases) and `tests/fixtures/test_live_read.py`
(discovery, per-experiment isolation, the results cache, the report). **Not** carried over are
Mini-Graph 1's gateway allow-list and retry cases, because Phase 2b's `test_gateway.py` covers both
with 40 tests and 2b's retry policy is the better one: it retries `RATE_LIMITED` and `TIMEOUT` with
bounded backoff and nothing else, where Mini-Graph 1 retried nothing below HTTP 500 and so never
retried a 429. **That resolves deviation V7** in the stronger direction. One test was nearly lost
with the file - the canary asserting the real master key is absent from `fixtures/real/` - and is
restored in `test_mapping.py`, alongside a new one for `ser.`-prefixed server-side keys.

**D-I3-07 - Drift is compared by shape, not by value.** `doctor --check-drift` opens a live
transport and compares `list_organizations`, `list_project_environments` and `list_experiments`
against the recordings with `shapes.diff`, so new experiments and changed numbers are not drift
while a renamed or vanished field is. Verified live: all three match the B0 recordings. The test
plants a removed field to prove the check is not vacuous, and asserts that a changed *value* is
**not** reported.

## D-I4: built during I4

**D-I4-01 - `guardian sim` takes the client-side key only, and refuses a server-side one.** Event
ingestion authenticates with `X-Environment-Key`, so the simulator never loads the master key and
therefore cannot change a flag or an experiment even by accident. A `ser.`-prefixed key raises
rather than being accepted as a convenience.

**D-I4-02 - The event name comes from the metric's `definition.event`.** Not its display name:
metric 480 "Refunds Requested" ingests `refund_requested`. Sending the display name would be
accepted and attributed to nothing, which is the worst kind of failure - a green run that produces
no data. `guardian sim --list-metrics` prints the mapping so nobody has to guess.

**D-I4-03 - A dry run makes no call at all.** The first version evaluated identities and merely
withheld the conversion events, which is not a dry run: an identity evaluation is itself the
exposure, so it would have changed the experiment's data. Arm inspection moved to an explicit
`--probe N` that states it adds exposures.

**D-I4-04 - The arm is read from Flagsmith, never assigned by us.** Each user's variation comes
back from the flag evaluation, because the experiment's own segment override decides it (B1 S9). A
simulator that assigned arms itself would fabricate the very attribution the experiment is meant to
measure, and the numbers would look fine.

**D-I4-05 - S10 solved, and pre-flight gets a reliable discriminator.** `list_feature_segments`
takes `environment` and `feature` (not `environment_api_key`), and returns
`segment_managed_by: "experiment"` plus `is_system_segment: true` for the experiment's own rollout
override. Pre-flight should test those fields rather than match `segment_name`, although the name
convention `experiment-<id>-rollout` identifies which experiment owns it. This closes the item left
open in `D-2B-29`. The argument names are not in the tool's advertised schema - it declares no
properties - so they were read off the server's own 400 response.

`D-I4-04` **S3 settled: `chance_to_win` is in the metric's good direction.** Live experiment 661, a
`decrease` metric with a variant whose failure rate is 85.04% against the control's 49.58% (lift
+0.7153, interval excluding zero), reports `chance_to_win = 0.0000`. P(metric higher) would be ~1.
`win_probability_semantics: good_direction` is now evidence-backed; the UNVERIFIED markers in
`policy.py` and `models.py` are cleared. Pinned by `tests/fixtures/test_s3_semantics.py` against
recorded payloads, so a refactor cannot flip it silently.

`D-I4-05` **`lift` is raw, `chance_to_win` is good-direction — deliberately kept apart.** They
disagree in sign on every decrease metric. We do **not** normalise at the mapping boundary: `lift`
is recorded exactly as Flagsmith reports it and `stats.normalise` applies `sign` at the point of
decision. Reason: `evidence_hash` is taken over the raw evidence (`D-I3-02`), and a stored row that
silently re-signed a reported number would make the audit trail unreproducible against the API.

`D-I4-06` **A wrong semantics setting fails closed, and that is tested.** Reading 661 as
`metric_higher` makes the interval and the probability disagree about which way is better; G5 raises
`direction_semantics` and the verdict is DATA_UNTRUSTED, not an inverted harm call. Kept as a test
rather than a runtime self-check: the contradiction is only detectable on a decrease metric with
computed inference, so a startup assertion would pass vacuously on most data.

`D-I4-07` **S9b deferred from I4 to I8.** "What is served in the seconds right after `complete/`"
cannot be answered by a read: it needs an experiment completed against the live API, which is a
write and needs an approval token (rule 2). I8 performs that write anyway, so the observation is
recorded there instead of spending an approval on a spike.

`D-I4-08` **`timestamp_unit` stays UNVERIFIED.** `GET /api/v1/environments/{key}/identities/`
returns 403 to the master key, so the simulator's own events cannot be confirmed from the API side,
and the events endpoint accepts a batch without echoing what it attributed. The unit stays a flag
(`--timestamp-unit`), defaulting to seconds. It affects the test instrument only, never a verdict.

`D-I5-01` **`guardian verdicts --live`.** The ladder now runs over evidence fetched from Flagsmith,
sharing `_report`'s construction deliberately: a verdict must be reached on exactly the evidence
`guardian report` prints, or the two commands could disagree with no way to tell which to trust.
`--detail` prints the per-metric comparison and is the artefact a person approves. An experiment
whose results are null is **not** skipped - the integrity gates are what should report that, and
dropping it would hide the case.

`D-I5-02` **Metric 381's ceiling is 0.60, demo-calibrated, and that is a deliberate compromise.**
A ceiling is compared against the Wilson lower bound. On live demo traffic experiment 661 puts
control at 0.4326 and the bad variant at 0.8013. A production-realistic 0.02 makes **control**
breach, which yields SYSTEMIC_FAILURE ("a rollback would not help") - outranking SEVERE_HARM and
routing to `notify_only`, so no rollback proposal is ever created. 0.60 sits in the window where the
variant breaches and control does not, so the ceiling reinforces the harm verdict instead of masking
it. The ladder is right and the demo traffic is the problem. Approved with that understood; both
readings are tested in `tests/unit/test_policy_live.py`, which asserts the *window* rather than the
literal number so a later re-calibration still has to satisfy it.

`D-I5-03` **Step 9's `policy.draft.yaml` could never be merged, and now can.** It keyed metrics by
NAME, wrote `critical`/`ceiling` instead of `criticality`/`abs_ceiling`, offered a `kind` vocabulary
(`conversion`/`guardrail`) the strict loader does not accept, and carried a `status: UNCONFIRMED`
key it would refuse outright. All 47 setup tests passed because none of them ever *loaded* the
draft. Fixed to emit policy-shaped output keyed by metric id, and the new tests merge the draft into
`policy.yaml` and run it through the real strict loader. Same lesson as `D-I2-08` and `D-I2-11`: a
test that stops short of the real consumer proves nothing.

`D-I5-04` **`max_results_age_minutes` stays 30, and idle experiments reading DATA_UNTRUSTED is
correct.** Experiments 494/495/496/654 are stale on age alone because nothing sends them traffic.
Raising the gate to enrich the demo would weaken a real safety property - never judging on numbers
that may describe a world that has moved. When a later milestone needs one of them to reach a
verdict, refresh it with `guardian sim --send`. Note that Flagsmith's `as_of` only advances when it
recomputes, so `stale_results` conflates "no new traffic" with "stale pipeline"; the conservative
reading is the same either way.

`D-I5-05` **Only metric 381 is critical.** `criticality` drives priority and `alert`, not the
verdict. A payment failure regression is the one case here that warrants paging; marking the
success-rate goal metrics critical would alert on every payment experiment. Approved at I5.

## I6

`D-I6-01` **`RESULTS_SOURCE=mcp` builds a deliberately minimal runtime** (`app._build_live_runtime`):
`McpResultsSource` over the real transport, a gateway with **no write backends**, a CLI channel, and
its own database `.guardian/live.db` so live evaluations never mix with the fixture world's dummy
experiment ids. `GUARDIAN_MODE=live` is refused there until I8 ("read-only until I8"), so a soak
cannot write even by misconfiguration. Proposal creation (DB rows only) is allowed in dry_run.

`D-I6-02` **`guardian watch --live` ends with `soak.check`**, which reads the run back from the
database rather than trusting stdout: only read tools in the action log, at most one open proposal
per experiment, no evaluation repeated on identical evidence, audit chain intact. Exit code 1 on any
problem. There is no `--interval`: the policy's 300 s is the floor and the poll interval is part of
the policy hash, so overriding it would change the hash and force re-evaluation.

`D-I6-03` **Event ingestion can be switched off per environment.** `POST /api/v1/events/` on
Development now answers `404 "This environment does not store events in Flagsmith."` (I6), so
`guardian sim --send` can no longer refresh metric results here. Identity evaluation (the exposure
half) still works. Not changed: enabling event storage is an environment setting, which is the
person's call. Consequence: experiments stay `stale_results` -> DATA_UNTRUSTED in the soak.

## I7

`D-I7-01` **I7 runs on a recorded replay of experiment 661**, as the user decided when event storage
stayed off (`D-I6-03`). `fixtures/replay_661/` holds the real I4/I5 payloads, served by
`FixtureTransport` through the real `McpResultsSource`, with "now" pinned one minute after the
results' `as_of` so the staleness gate does not fire. Only the one-row `list_experiments` page is
derived (from the experiment payload); nothing was invented. `guardian watch|review|inbox|audit
--replay` selects it and uses `.guardian/replay.db`; `--live` uses `.guardian/live.db` (`app.db_path`).

`D-I7-02` **Preflight was also checked against the real server**: live `get_experiment` 661 has the
same key set as the recording, `planlib.preflight` returns no failure, and the plan built from it
is `experiment_rollout(rollout_percentage 0)` then `experiment_complete(rollout_decision control)`.
Not a committed test (needs the key); the offline test pins the recorded shape.

`D-I7-03` **The approval request now carries each step's real tool and arguments**, and the terminal
prints `tool({args})  NOT EXECUTED (dry run)` under every step (`executed` is true only in `live`
mode). Prose descriptions alone hid what would actually be called.

`D-I7-04` **No live WINNER exists, so the rollout half of the checkpoint uses the demo fixtures.**
A rollout proposal needs a real winner and none of the live experiments is one; a winner would have
to be fabricated. Drive the rollout in the fixture world (experiment 9001) and the rollback on the
661 replay.

## I8

`D-I8-01` **The SIMULATED end step is replaced by `guardian/adapters/live.py`.** `MgmtBackend` performs the verified
Management API routes (`experiment_complete`, `experiment_rollout`), `McpWriteBackend` the allow-listed MCP write tools
on the experiment's own flag, and `LiveProber` P9's identity probe. No id translation, unlike the sandbox adapters: a
live plan already names the experiment's real ids. The route table is asserted against the instance's own recorded
OpenAPI document (path and method), so a live write cannot be aimed at a URL that does not exist.

`D-I8-02` **Production is refused by exact id here, never by scanning the payload text.**
`prod_name_markers` contains "prod" and "live", which match innocent words ("product_banner", "delivery"), and
`str(119157) in blob` also matches the id 1191570. So this layer walks the arguments and compares integers exactly;
refusing by NAME stays in setup and the gateway, where environment names are known rather than guessed. The existing
sandbox adapter's blob check is left as it is - it only ever sees `guardian_demo_*` flags.

`D-I8-03` **A replay may never drive a live write.** The replay's clock is pinned one minute after the recording's
`as_of` precisely to get past the staleness gate; doing that on an irreversible call would be faking freshness, so
`RESULTS_SOURCE=mcp` + `GUARDIAN_REPLAY_DIR` + `GUARDIAN_MODE=live` is refused outright. No override was built: a
safety bypass nobody asked for is worse than not having one.

`D-I8-04` **Regression test changed (rule 7): `test_live_mode_is_refused_until_the_write_path_exists`.** It asserted
`NotWired("read-only until I8")`, which this milestone is. Replaced by the two properties that still matter: a dry run
has no write backend and no prober at all, and an unknown `GUARDIAN_MODE` is refused. Flagged here and at the I8
checkpoint, as rule 7 requires.

`D-I8-05` **The live runtime discovers every environment key up front**, Production's included, because a live apply
resumed in a fresh process (status SHIFTING or PARTIAL) skips discovery and the gateway injects the key by environment
id - an empty registry would refuse the retry of a half-applied plan. A known key is not a usable one: a write naming
119157 is refused by the gateway (`ENV_NOT_ALLOWED`) and again by the backend, asserted end to end.

`D-I8-06` **P8 polls before calling a mismatch.** A real server can take seconds to show `complete/`, and a single read
would report a successful rollback as PARTIAL and alert a person for nothing. `readback_attempts` is 1 in fixture mode
(so every existing partial-state test is unchanged) and 6 x 5 s live. Only what the server says is ever trusted.

`D-I8-07` **`shift_v2` stays off for live.** Development is a v2-versioning environment, but on a REAL experiment
`complete/` itself decides what the feature serves (`D-2B-06`), so the flag-version sequence would be extra writes for
no gain. It is kept for the sandbox, where the experiment is simulated and only the flag is real. So I8 tested the v1
shape of the shift live and the v2 sequence stays covered by the sandbox and fixture suites.

`D-I8-08` **The live half of I8 is blocked, and not by this code.** Every live experiment, 661 included, now reads
DATA_UNTRUSTED on `stale_results`: event storage is off on Development (`D-I6-03`), so `as_of` never advances. With
`revalidate_before_apply: true` a live apply therefore ends `voided_before_apply` and writes nothing - the machinery
working as designed. Raising `max_results_age_minutes` would weaken a real safety property (`D-I5-04`), so the only
honest unblock is the person enabling event storage and re-running `guardian sim --send`.

`D-I8-09` **`guardian refresh` - the real answer to `stale_results`.** Results only carry an `as_of` from the last
recompute, and the instance has verified routes to request one (202 live). So the fix was never to weaken
`max_results_age_minutes` (`D-I5-04`) but to ask for the recompute. It changes nothing any identity is served and no
experiment or flag configuration, so it needs no approval token, is allowed in `dry_run`, and is deliberately **not**
in the gateway's `WRITE_REGISTRY` - asserted, so it can never be smuggled into an approved plan. It is still audited,
logged, environment-guarded and stopped by the kill switch, and the body is always `{}`: the route declares a required
`Experiment` body and a populated one could overwrite the experiment. 429 is a cooldown, not a failure.
The monitor never calls it, so a soak stays read-only; `soak.check` allows the two refresh tools by name and is now
scoped to its own run, since the live database outlives one soak.

`D-I8-10` **`guardian sim --send` stays broken and is no longer needed.** `POST /api/v1/events/` answers
`404 "This environment does not store events in Flagsmith"` because this environment's events live in a warehouse
connection; the person's own testing app feeds it through the SDK (`enable_events=True`, `track_event`), 15,920 events
and counting. Re-pointing the simulator at the SDK's ingestion path would be new unverified work for no benefit now
that real traffic exists. `guardian sim --probe` and `--list-metrics` are unaffected. Revisit only if the demo ever
needs synthetic traffic again.

`D-I8-11` **The irreversible end of 661 was driven by the agent on the owner's explicit instruction.** The owner
confirmed the experiment by name, then said "drive the irreversible end 661". Nothing was bypassed: the plan, its
hash, the A1 token, revalidation and the typed phrase `END 661` all went through the normal path, via
`ScriptedChannel`, which produces the same decision JSON a person's terminal does. The approval is recorded as
**`human:ghazanfar-via-claude`** with a comment naming the instruction, so the audit trail says plainly that the
decision was the owner's and the keystrokes were the agent's rather than implying a person sat at the prompt.
The default stays the opposite: a person drives the gate, and `guardian review` prints
`APPROVING WILL WRITE TO FLAGSMITH` before asking.

`D-I8-12` **The live rollout (ROLLOUT_WINNER) half of I8 was not done and should not be faked.** No live experiment is
a winner and inventing results would corrupt the one thing the system exists to judge (`D-I7-04`). The rollout path
stays covered by the fixture suite, the stub-server tests (including the `rollout_variant` option-id body) and the
sandbox. Record it as "rollback proven live, rollout proven against a stub" rather than claiming both.

## I9

`D-I9-01` **The real cleanup target is `dtw-code/Flagsmith_dummy`** at `C:/Users/KIIT/Desktop/AI_Proj/Flagsmith_dummy_app`
- the Streamlit app that has been feeding events to Flagsmith. The user chose it over the demo app when told that
`fixtures/demo_app` only references `checkout_cta`, so a cleanup for 661's flag would have found nothing there.
`guardian.yaml` now names it (`target_repo_path`, `github.repo`, `default_branch: main`).

`D-I9-02` **The live runtime gained the cleanup wiring** (`repo_path`, its own `worktree_root`, `cleanup_dir`, coder,
GitHub) - it was read-only through I8, so `guardian cleanup --live` had no repository at all. The git and gh backends
are added **only in live mode**, so I8's guarantee holds exactly as written: a dry run has no write backend of any
kind. Asserted now through `app.build_runtime`, not just a hand-built gateway. GitHub stays `FakeGithub` unless
`GITHUB_MODE=real`, and nothing can push without an A3 token regardless.

`D-I9-03` **`guardian setup --only llm` was inert for the coder.** `OpenRouterCoder` only ever read `LLM_MODEL_CODER`
and `ALLOW_SOURCE_TO_LLM` from the environment, so the model id and the `llm_for_code` consent that setup wrote into
`guardian.yaml` were ignored. `app.build_coder` now builds it from the config plus the broker's key, and the coder
takes an explicit `consent` argument; the environment variables remain one-off overrides.

`D-I9-04` **A target repo with no tests can never pass cleanup verification, and that is correct.**
`Flagsmith_dummy_app` had none, so `pytest` exited 5 and `cleanup.compare` reported `tests_error`
("the test run did not complete"). Rather than weaken the guard, tests were written for the flag-gated behaviour:
`get_effective_success_rate` is extracted from `app.py` by AST and executed on its own, because importing the module
runs Streamlit and evaluates live experiment flags. They are in two deliberate groups - invariants that must survive
the cleanup (the control path is the identity, an unknown variation behaves as control, `track_event` survives) and
the `high_failure` arm that a correct cleanup must delete along with its tests. Baseline: lint rc=0, 12 passed.

`D-I9-05` **There are two different `cleanup.yaml` schemas and only one is read.** `cleanup.Config.load` reads
`<target repo>/cleanup.yaml` (`sdk_calls`, `exclude`, `keep_patterns`, `window_lines`, `max_changed_lines`,
`commands`), while `guardian setup` writes a *different* shape to the project root (`repo_path`, `language_pack`,
`limits`, `llm_allowlist`) that nothing loads. The per-repo file is the real one and now exists in the target repo,
with no `build` command on purpose: importing `app.py` would make live Flagsmith calls. Reconcile the setup writer
at I12; it is a documentation bug, not a safety one.

`D-I9-06` **`flags stale` now takes `--live`/`--replay`** like the other commands. It read the fixture database, so it
silently reported nothing for live proposals. Against the real repo it correctly reports
`STALE payment_failure_guard prop_1355fb3f53ee VERIFIED local_hits=4`.

`D-I9-07` **A pre-existing test failure found by running the full slow tier: `test_real_mode_needs_a_repo_and_a_token`.**
It expected `NotWired` but got `MissingSecret`, because `build_runtime` passes `broker.require("GITHUB_TOKEN", ...)`
as an *argument* to `RealGithub(...)`: with no token anywhere, the broker raises before `RealGithub` can validate the
repo, and the exception type escapes unconverted. The test therefore only ever passed on a machine that happened to
have a GitHub token in its environment, keyring or `.env` - this machine has none, since setup's `github` step was
skipped. Proved pre-existing by running it at `ea241df` (pre-I9), where it fails identically, so it is **not** an I9
regression. Fixed in the code rather than the test: that site now catches `MissingSecret` as well and raises
`NotWired`, so the CLI shows the broker's actionable "run `guardian setup --only github`" instead of a traceback.
The same site now also falls back to `guardian.yaml`'s `github.repo`, which I10 needs.

`D-I9-08` **The coder's request is shaped from the model's published capabilities, not from an assumption.** The user
chose `nvidia/nemotron-3.5-lightning:free`, and OpenRouter's own `/models` listing shows the free variant declares
**no `response_format` and no `structured_outputs`**, while the paid `nvidia/nemotron-3.5-lightning` declares both.
The coder sent `response_format: {"type":"json_object"}` unconditionally, so it was sending a parameter that model
does not accept. Now `OpenRouterCoder.json_mode()` asks the listing once and sends it only where it is declared;
unknown or unreachable means no (the conservative answer that works everywhere), and a failed probe never fails a
cleanup. Same principle as reading the instance's OpenAPI document instead of trusting the docs.

Three things followed from it:

- **Parsing.** Without a JSON mode the answer arrives fenced, after reasoning, or with commentary. The old
  `re.search(r"\{.*\}")` is greedy and spans the first brace to the last, so one stray brace in the prose made it
  parse nothing. `first_json_object` scans balanced objects, ignoring braces inside strings, and takes the first that
  carries the key asked for. The prompt also now says "no fences, no commentary" when there is no JSON mode.
- **Where the answer lives.** This is a reasoning model, and such a model can leave `content` empty and speak in
  `reasoning`. An unreadable answer is indistinguishable from "no edits needed", which would silently pass a cleanup
  that did nothing, so `message_text` reads `content`, then `reasoning`, then content parts.
- **`guardian setup --only llm` had the same bug and would have rejected the user's model**, refusing to store the
  key: its probe also always sent `response_format` and read only `content`. It now shares the coder's logic, and
  asks for 2048 completion tokens because a reasoning model needs room before it answers.

A free tier also rate limits, so the transport retries 408/409/429/5xx with bounded backoff: a 429 is transient, not
bad model output. `max_tokens` is set explicitly (16,000); context is not a worry, the model offers 1M.

`D-I9-09` **A failed code cleanup is now `CLEANUP_FAILED`, which is retryable; `FAILED` stays terminal for a failed
rollout.** `FAILED` had no outgoing transition and was the only outcome of any cleanup error, so one stale worktree
path, red baseline or empty model answer permanently blocked that flag from ever being cleaned up - while the
dangerous part, the traffic shift, was already VERIFIED and the flag already served the safe state. The rollout keeps
its terminal `FAILED`, because code must never be cleaned up for a flag whose shift did not complete; A3 and A4 are
untouched. Also added to `STATES`, to `OPEN_STATES` (a cleanup to retry is still open work) and to `flagscan.REACHED`
(a flag whose cleanup failed is still a stale flag). **Three assertions in `test_cleanup.py` encoded the old
conflation and were changed** (rule 7), plus a new test that the retry works and that a failed rollout still cannot
reach cleanup. The one stuck proposal was repaired with an audited direct update, since `FAILED` has no transition out.

`D-I9-10` **The schema example in the coder prompt taught weak models to answer with placeholders.** It showed
`{"path":"...","old":"exact text that occurs once in the file"}`, and both free models answered with a literal `"..."`
path, refused as `out_of_locality`. The prompt now names the rules explicitly, lists `allowed_paths` in the payload,
says `old` must be copied verbatim and occur exactly once, and carries a worked example with real content. A strong
model infers the intent; a cheap one copies the template, which is the whole point of supporting cheap ones.

`D-I9-11` **Reasoning tokens were eating the answer.** Measured on this job: `finish_reason: "length"` with
`completion_tokens: 16000`, of which **14,975 were reasoning** - the JSON was cut off mid-string, `extract_edits`
found no balanced object, and it looked exactly like "no edits needed" on every model tried. The budget now comes from
the model's own published `max_completion_tokens` (32k floor, 64k ceiling), `reasoning: {"effort": "low"}` is sent to
models that declare `reasoning` (this is mechanical search-and-replace, not a puzzle), and a truncated answer is
recorded as a note instead of passing silently as an empty cleanup. A model that declares `reasoning` but rejects the
shape gets one retry without it.

`D-I9-12` **Line endings made every correct edit unapplicable on Windows.** The model answers in `\n`; a file checked
out with `core.autocrlf` holds `\r\n`; `apply_edits` demanded an exact match, so a semantically perfect edit matched
zero times and the cleanup was refused regardless of which model produced it. `cleanup.match_text` now tolerates the
mismatch when looking for the text and rewrites the replacement to the file's own endings, so no file gains mixed
endings. Two matches or none are still refused - the tolerance is only about `\r\n` versus `\n`.

`D-I9-13` **The two cleanup limits adapt to the code instead of being tuned per repository** (asked for by the user:
it must work for future code, not just one app). `window_lines` was a fixed "within N lines of a reference", which
cannot fit both a 50-line module and a 650-line one - 15 refused correct work here and 60 was me hand-tuning a
constant for one repo, the same brittleness. Locality is now the **span the flag occupies in that file plus a
margin**: tight where the flag sits in one place, wider where it is genuinely woven through, with no tuning.
`max_changed_lines` defaults to **`auto`** = 120 + 25 per reference beyond the first, hard ceiling 1000, so removing a
flag read in a dozen places is allowed to cost more than one read in a single place; an integer still pins it. Every
other guard is unmoved, and all 33 cleanup/mutation tests still refuse every bad diff.

`D-I9-14` **A working copy that disappears no longer wedges the cleanup.** The action log is append-only, so
`git:worktree_add` stays "SUCCEEDED" forever, and the gateway then answers SKIPPED while the directory is gone -
after which `baseline` **passed vacuously**, because a missing directory has no `cleanup.yaml` and therefore "no
commands configured". Three fixes: `load_job` sends a job whose working copy has vanished back to the step that
creates it; `create_worktree` re-creates it under an idempotency key of its own when the gateway skips but the
directory is absent; and `baseline` refuses outright when the copy is missing or when no check command is configured,
because a cleanup that cannot be verified must never read as green.

`D-I9-15` **Prose was being classified as code, which made a residual reference impossible to clear.**
`_is_text_line` only looked at how a line STARTS, so the second and later lines of a docstring counted as code: a flag
named mid-docstring was a blocking `residual_reference` that no cleanup could fix, since cleanup must not rewrite
prose - the opposite of the intent stated in that very function ("mentions in comments and docs are reported, not
failed"). `prose_lines` now uses `ast` for docstrings and `tokenize` for comments on Python files, so a string used as
a value (`get_flag("the_flag")`) is still correctly code, and falls back to the old heuristic elsewhere.

`D-I9-16` **Open gap, for the user to decide: a cleanup can turn passing tests into skipped ones and still read as
green.** On this run the baseline had 12 passing; afterwards 2 passed and **8 skipped**, because the helper in the
target repo's tests skips when the function under test is gone. `cleanup.compare` only looks for new failures and for
"no tests ran at all", so a drop from 12 passing to 2 is invisible to it. Here the cleanup was independently verified
correct - the function and every caller went together, so there was nothing left to assert - but the mechanism is
wrong: coverage loss should be surfaced. Recommended fix is to report a fall in the passing count (blocking, or at
least shown at A3). Not changed now, because it would block the diff produced at I9 and the call is the user's.

`D-I10-01` **The A4 delete aims at the configured project and the recorded flag id, not at "the first one listed".**
`finish_graph.project_id()` walked `list_organizations` → `list_projects_in_organization` and took `[0]`. That
ordering is not guaranteed, so a second project in the organisation would point an irreversible `feature_delete` at
the wrong `project_pk`. It now uses the configured project id (`rt.source.project_id`) and falls back to discovery
only when the source does not name one. Separately, the flag in the plan is re-read live before the gate and again
immediately before the call: it must exist in that project under the recorded `feature_id`. A flag already gone, or
recreated with a new id, refuses as `target_mismatch` rather than asking a person to approve a delete that cannot be
the right one. `request_a4`'s edge became conditional so that refusal is honoured - it had no way to refuse before.

`D-I10-02` **The cleanup job's verification artefacts are recoverable, because losing them stranded an approved
commit.** `baseline.json`, `after.json` and `residual.json` are files beside the worktree, not rows. I9's were gone
by I10, so the A3 gate died with a `FileNotFoundError` although the branch, the commit and the 148-event audit chain
were all intact - the one state a cleanup cannot afford to keep outside the database. `_artefacts` now recovers: the
test numbers come from the `BASELINE_DONE` and `VERIFICATION_DONE` events that recorded them, and the residual
mentions are **re-measured** from the committed tree rather than reconstructed, since the commit is the truth.
Recovery is audited as `ARTEFACTS_RECOVERED` and rebuilds the same plan hash, so an approval still binds exactly what
was shown; a test pins that. With neither disk nor audit trail the gate refuses (`artefacts_lost`) instead of quoting
numbers nobody measured.

`D-I10-03` **Only the coder's edits reach the commit; verification byproducts are put back first.** The approved A2
commit step runs `git add -A`, so anything a baseline or verification run writes into the working copy rides into the
commit - a tracked `.pyc`, recompiled by the test run, reached PR 1 that way. The person approves
`cleanup.unified_diff` over the edited files, so a commit that contains more than that is a commit nobody approved.
The `commit` node now restores every tracked change and deletes every untracked file that is not one of the paths in
`file_edits`, audited as `BYPRODUCTS_DISCARDED`. The commit step itself is unchanged, so the A2 plan hash still
matches the approved one - which is why the fix lives in the graph, which knows the edits, and not in the backend,
which only knows the plan. PR 1 was left as it is: correcting it needs a force push, which this code deliberately
cannot do.

`D-I10-04` **`git status --porcelain` is not parsed anywhere.** The first version of `D-I10-03` read it and sliced
`line[3:]`, which silently truncated the first path: `git.run` strips its output, taking the leading space of an
unstaged change with it, so ` M app.py` became `M app.py` and the pathspec `pp.py`. Changed paths now come from
`git diff --name-only HEAD` and `git ls-files --others --exclude-standard`, which return plain path lists.

`D-I10-05` **The A4 target check must stay silent on a resume.** `D-I10-01` refuses when the project does not list
the flag under the recorded id — but a crash between the delete call and its outcome leaves the flag legitimately
gone, and `delete_flag`'s reconcile path is what reads that correctly (it records the effect without a second call).
The new check spoke first and refused with `target_mismatch`, breaking crash resume; the slow tier caught it
(`test_s12_crash_around_the_delete_resumes_without_a_second_delete[True]`). The check now runs only when step 301 has
no STARTED or SUCCEEDED row, so it guards the first call and never the recovery.

`D-I10-06` **Secrets are in `.env`, not the keyring — `PROGRESS.md` said otherwise.** Every runtime `SecretStore` is
built as `SecretStore(path=ROOT / ".env")` with `use_keyring=False`; only `guardian setup --keyring` opts in. `.env`
is git-ignored, so invariant 4 still holds, but the resume note claiming "credentials are in the user's keyring; this
build never reads `.env`" was simply wrong and is corrected. It surfaced as a test that only passed while no
`GITHUB_TOKEN` existed anywhere: `test_real_mode_needs_a_repo_and_a_token` deleted the environment variable, and the
store answered from `.env` instead. The test now hides that one secret at the store, whatever holds it.

## D-I11: built during I11

`D-I11-01` **Starlette, not FastAPI.** The plan said FastAPI, but four routes and one urlencoded form need no router
and no response models, and FastAPI would be a genuinely new dependency. Starlette and uvicorn already arrive with
`mcp`, which runs its own server on them. They are now pinned in `requirements.txt` anyway, because
`guardian/web/channel.py` imports them directly and a direct import deserves a direct pin: a transitive dependency
can be dropped by whatever brought it in. `sse-starlette` is installed too but unused - a plain `StreamingResponse`
with `text/event-stream` is the whole of SSE here.

`D-I11-02` **Nothing that binds a decision comes from the browser.** The page posts only what a person can know:
decision, name, chosen variation, typed phrase, comment. `evidence_hash`, `plan_hash`, `proposal_id` and `gate` are
filled in from the request this process is holding, and the hashes are not form fields at all, so a forged or stale
post has nothing to say. `WebChannel.decide` also refuses a form rendered for another proposal or gate (a tab left
open), refuses an approval that names no person, and refuses a `chosen_variation` outside the request's candidates.
The typed phrase is passed through **verbatim**: the gate judges it, because the gate is the only thing that may.
This is what "no decision logic in the page" means operationally, and it is what `test_the_browser_cannot_substitute_
a_plan_hash` pins - it posts `"f" * 64` as the plan hash and the proposal still records the real one.

`D-I11-03` **`--web` is a per-run flag, not a `channels:` config entry.** `cfg.channels` exists and defaults to
`["cli"]`, but a channel chosen in config would mean a server starting for commands that never ask anything. The flag
starts the server, prints the localhost URL, and stops it in a `finally` when the graph returns, so a run either has a
browser waiting or has no open port at all. The server binds 127.0.0.1 and `serve()` raises on any other host: this
is a single-operator tool, and there is no authentication beyond CSRF to make it safe anywhere else.

`D-I11-04` **An unanswered request aborts rather than hanging.** `ask` waits at the gate's own `ttl_minutes` and then
raises `Abort`, which `_drive_inner` already turns into "no decision given; proposal stays pending". Closing the
browser therefore behaves exactly like Ctrl-C at the terminal prompt. A gate that blocked forever would hold a live
run open with an irreversible plan approved-but-unexecuted, which is the worst state to leave behind.

`D-I11-05` **Slack stays dropped**, as `Q7` ruled at I0. The status board's "optional Slack channel" was that option;
it is declined, not deferred. `cfg.channels` still accepts `"slack"` and `config.py` still requires
`SLACK_BOT_TOKEN` when it is listed, but nothing reads it, and the wizard's step 10 remains a skip path.
**Superseded in part by `D-K-01`**: one-way notices are built. Approval *from* Slack is still declined, for the reason
given here.

## D-I12: built during I12

`D-I12-01` **A delete whose answer was lost is not a failed delete.** The chaos runner's first full pass over the
finish path found it: inject a 500 *after* `feature_delete` takes effect, and the flag is really gone while the
proposal sits at `PR_MERGED` with `delete_failed`. That state is permanent, not transient - a retry deletes nothing,
gets a 404 and fails again, so the database and the project disagree for good. `delete_flag` now does on the error
path what it already did on the success path: it looks. If the flag is still listed the error stands and the flag
stays; if it is gone, the call took effect and only the response was lost, so the step is reconciled (no second
call) and the proposal reaches FLAG_DELETED, audited as `DELETE_RECONCILED`. This is the same rule I8 settled for
the apply path - trust the read-back, never the call's own answer - applied to the one irreversible call that had
been missed. Two tests pin both sides, because a chaos finding that is not also a test is a finding that can come
back.

`D-I12-02` **`verdicts.py` is NOT folded into `report.py`, although the carried-forward table said I12 would.**
The table itself calls the move "cosmetic": the two files are 141 and 134 lines, `report.py` already delegates to
`verdicts` in four places, and nothing is duplicated between them. Against zero behavioural gain stands the fact
that this is the code path producing every verdict a person is shown, and that the merge would land in the final
milestone with no time to live with it. This project's own rule of thumb says anything that decides a number gets
the most care; the most careful thing available here is not to touch it. Recorded as declined, not forgotten.

`D-I12-03` **Chaos now covers the finish path, and the table reports where a fault LEFT things.** The eight apply
invariants only ever watched A1, where traffic moves; A4 is where the irreversible call lives, and I9 and I10 found
ten bugs between them by running those paths for real. Seven more invariants now hold over `finish`: no delete
without an A4 approval recorded first, at most one effect, database and project agreeing on whether the flag exists,
never deleted while the pull request is unmerged, exactly one A4 approval row, a non-deleting run always saying why,
and the audit and secret checks. Each run builds a real worktree and a real pull request, so the default is every
fault once (`--finish-runs`), not thirty.

The output gained a second state column for a reason. Reporting only the final state made `probe_liar` read as
"VERIFIED 3", which looks like a lying probe being believed; what actually happens is that it fails closed to
`PARTIAL` and a person re-running the command then verifies honestly. The fault table is evidence about behaviour,
so it has to show the behaviour under the fault, not just the state after a human fixed it.

`D-I12-04` **A line-ending "normalisation" destroyed two files, and the repository does not need it.** The pattern
`open(p, "w").write(open(p).read())` truncates before it reads, because Python evaluates the `"w"` open first. It
emptied `checkpoints/I11.md`, which was then committed at zero bytes, and `docs/ARCHITECTURE.md` on the day it was
written; both were restored by hand. The real lesson is the other one: the whole exercise was pointless. Git
normalises these files to LF on commit anyway - every such write printed "CRLF will be replaced by LF the next time
Git touches it" - so converting working-copy endings achieved nothing and cost two files. Read into a variable first
if a file must be rewritten in place, and do not rewrite one only to change its line endings.

`D-I12-05` **Repository readiness: a target without tests is refused, and the pull request states the counts before
and after.** Two halves of one problem, both found by asking what the safety net actually measures.

*Readiness.* `baseline` refused only when **all three** of lint, build and test were unconfigured. So a repository
with a lint command and no tests passed the check, a model was let loose on it, and `compare` afterwards had nothing
to compare - the verification was ceremony. A `test` command is now required (`no_test_command`), and the suite must
actually collect something (`no_tests`): a cleanup verified against an empty suite is not verified. Red tests are
still fine and deliberately so, because `compare` only objects to failures that are **new**; it is the absence of
tests, not their failure, that makes a repository unsafe to edit. `docs/TEST_READINESS_PROMPT.md` holds the prompt a
repository owner can hand any coding agent to get a suite worth having, whose central rule is that every test must
be shown to fail when the code it covers is broken.

*The numbers in the pull request.* `run_checks` now also parses `skipped`, `xfailed`, `deselected` and a total
`ran` from the runner's output - `skipped` matters as much as `passed`, and it was not even being measured, which is
why `D-I9-16` was invisible rather than merely unblocked. The PR body carries a before/after table built from those
parsed counts, with the delta on each row, and a bold paragraph naming the numbers when fewer tests pass than before.
The same sentence appears in the A3 evidence, so the drop is visible at the gate as well as in the PR. These counts
are deterministic by construction: they come from the test runner's own output, parsed by plain code in a worktree
the model cannot reach, and the model is never asked to summarise them. That was the requirement - a coder model
must not be the source of the evidence used to judge its own diff.

`D-I9-16` is still not blocking, which remains the operator's call. It is now impossible to miss.

`D-I12-06` **Anything the pull request body quotes has to be recoverable, or the approval stops binding.** Adding
lint and build rows to the verification table broke `D-I10-02`'s recovery path: the on-disk artefacts carry those
results, the audit trail did not, so a body rebuilt from the audit trail said "FAIL (exit None)" where the original
said "pass". A different body is a different plan hash, so the A3 approval no longer matched and the gate asked
again - which the recovery test caught immediately, since that test exists to assert the rebuilt plan is identical.
`VERIFICATION_DONE` now records the lint and build outcomes too, recovery rebuilds them, and a result that was never
recorded renders as "not recorded" rather than being invented as a failure. The general rule, worth remembering
before adding anything to an approval screen: **every value shown at a gate must be reconstructible from the audit
trail, because the hash of what was shown is what the approval is bound to.**

`D-I12-07` **`guardian setup` wrote a `cleanup.yaml` that nothing could read, so it configured a target repository
without configuring anything.** Found while answering whether the readiness prompt alone makes a repository ready.
Wizard step 7 asked for the target repository, suggested its lint/build/test commands, ran them as baselines - and
then wrote the result to `<this project>/cleanup.yaml`. But `cleanup.Config.load` reads
`<target repository>/cleanup.yaml`, and the document being written used a different schema entirely: `repo_path`,
`branch_prefix`, `language_pack`, `limits`, `excluded_globs` and `llm_allowlist` are all rejected by the strict
loader, and `commands` held lists where it wants strings. `Config.load(".")` on the file setup itself produced
raises `unknown keys`. Nothing in the codebase ever loaded it.

The consequence was concrete and would have hit the next repository: an operator runs `guardian setup`, answers
every question, adds a test suite, and the first cleanup still refuses with `no_test_command`, because their
repository has no valid `cleanup.yaml` at all. The two real ones in this project were both written by hand.

It now writes into the target repository, in the schema the loader accepts, and **never overwrites an existing
file** - a hand-tuned `window_lines` or `keep_patterns` is worth more than anything guessed here. When no test
command was accepted it says so, naming the prompt, because that repository will be refused.

The dead file at this project's root was deleted with it. `Config.load(".")` raises on it, nothing loads it, and
leaving it there teaches the next reader the wrong schema and implies this repository is itself a cleanup target.
The fast gate is unchanged by its removal (543 passed), which confirms nothing depended on it. `INTEGRATION_MAP`
`V4` had called a root `cleanup.yaml` planned work; the plan was wrong about where such a file belongs - it travels
with the repository being cleaned, not with the tool.


## J — single command, web UI for every decision

`D-J-01` **The graphs were already web-ready; only the driver blocked.** Every gate is a LangGraph `interrupt()`
checkpointed to SQLite; `review._drive_inner` blocks in `channel.ask`. `DbChannel.ask` records a `pending_asks` row
and raises `Waiting` (an `Abort`), which the existing driver already treats as "nothing decided, state kept". So
`review.py`, the four graphs and the gateway are unchanged. The old blocking `WebChannel` (`--web`) stays.

`D-J-02` **Answer = `build_decision(request, form)`, extracted from `WebChannel.decide`.** Same function for both
channels, so a hash, gate or proposal still never comes from the browser. The answer endpoint adds three server checks
on top: the ask is still `open`, the A1 plan/evidence hashes still equal the proposal's (else the ask is withdrawn and
the person told to look again), and the typed phrase matches. A2-A4 are bound by the graph itself on resume (diff
hash, scan hash). Double submit is a no-op returning the first answer.

`D-J-03` **An answer is consumed after the drive returns, not when handed over.** A crash in between replays the same
decision into a replay-safe graph instead of losing it. A decision the graph rejects (`invalid`) is spent in memory
and the next `ask` opens a fresh question carrying the reason.

`D-J-04` **Nobody watching: the proposal waits at its gate forever, nothing is auto-approved.** One refinement: an A1
ask older than its own `ttl_minutes` (60) is withdrawn and its graph thread deleted, so the person is re-asked with
re-validated evidence instead of approving numbers from an hour ago. The home page shows how long each ask has waited.

`D-J-05` **`NEXT_STEP` (nextstep.py), derived from `db.STATES`; a unit test fails on a missing state.** `CLEANUP_FAILED`
maps to nothing: retry is a person's call, never a loop. `PR_RAISED` runs the finish graph, whose first node is a
read-only merge check (poll every 120 s). Dry run ends at `APPROVED` with the preview recorded - there is no write
backend, so nothing later can run; the proposals page says so.

`D-J-06` **A3 coverage loss (`D-I9-16`): warn plus a required tick**, per the plan's recommendation. The card shows the
before/after counts; approving without the box is refused on the server.

`D-J-07` **Stack: Starlette + server-rendered HTML** (the I11 framework), a 3 s version poll that reloads only when no
form field is focused or filled. Every POST goes through `_guard` (Host, Origin, CSRF) and `current_approver()`; a test
fails if a POST route skips `_guard` (the Phase 5 hook).

`D-J-08` **Not done in this pass:** pre-cycle `refresh` of results (needs the recompute call wired into the runner);
GitHub login (Phase 5); chaos extension for `guardian run` (Phase 4); scenarios S15-S18 as `demo run` entries (covered
by `tests/fixtures/test_runner_web.py` instead). Questions 1, 3 and 4 of the plan are answered by defaults: all
experiments, warn plus tick, 300 s. Question 2: rollback is the same A1 gate and typed phrase (`ROLLBACK` proposals).

`D-J-09` **Phase 4: the runner is killed at eight graph nodes around A1 and the apply, and resumed in a new process**
(`tests/fixtures/test_runner_crash.py`, slow tier). Every case ends with one SUCCEEDED `experiment_complete`, one A1
approval, one answered A1 ask, no duplicate open ask, and a verifying audit chain. Not yet extended to A2-A4 or into
`guardian demo chaos`.

`D-J-10` **UI times** are shown as the operator's local clock with the offset spelled out, plus "n ago"; the raw ISO
value is the tooltip. The trace is sorted by parsed time (newest first), not by string, because audit and gateway rows
format timestamps differently.

`D-J-11` **Phase 5, GitHub login.** `--auth github` turns on the OAuth web flow; only a user whose own token sees
`permissions.admin` on the target repository (owner or admin) gets a session. The user's token is used for two reads and
dropped: never stored, logged or put in the cookie. Session = HMAC-signed cookie (login, repo, expiry; 8 h), HttpOnly,
SameSite=Lax (Strict would drop the cookie on the redirect back from GitHub), Secure when `--base-url` is https. A
`LoginGate` middleware blocks every route except `/login` and `/auth/*`; `require_owner` runs first in `_guard`, which every
POST route calls (a test enumerates them). `answered_by`, the approval actor (`human:<login>`) and the kill-switch audit all
carry the GitHub login; logins, denials and logouts are audited. A non-local `--host` without `--auth github` is refused, and
a login config with a missing secret fails closed before anything listens. Needs `GITHUB_OAUTH_CLIENT_ID`,
`GITHUB_OAUTH_CLIENT_SECRET`, `GUARDIAN_SESSION_SECRET` (>= 32 chars) in `.env` or the environment, and the callback URL
`<base-url>/auth/callback` registered on the OAuth app. Scope `repo` is needed to read permissions on a private repo.
**Not verified against github.com**: tests use a fake API; the real round trip needs an OAuth app and a person's browser.

`D-J-12` **"Retry cleanup" button** on a `CLEANUP_FAILED` proposal (`POST /proposals/<id>/retry-cleanup`, behind `_guard`).
It makes the one transition the cleanup graph already makes on its own retry (`CLEANUP_FAILED -> CLEANUP_OFFERED`), as a named
human and audited; the runner then drives the unchanged graph, which asks A2 and A3 again. `NEXT_STEP` is unchanged, so a
failed cleanup is still never retried automatically. Any other state answers 409 and changes nothing.

## D-K: built during K (Slack notices)

`D-K-01` **Slack is built, one way only, which supersedes `D-I11-05` without reversing its reasoning.** `Q7` dropped
Slack at I0 because an approval *from* Slack needs a public HTTPS callback and a second place where a decision can be
made. That is still true and still declined. What K builds is a notification: a message says a gate is open and links to
the web UI, where the person answers under the login, Host, Origin and CSRF checks that already exist. **There is no
inbound route at all**, so "nothing is ever auto-approved" holds by construction and not by a check. A message carries
no token, hash, typed phrase or diff; the typed phrase especially, because it is the thing that proves a person looked
at the real page, and a channel is a place other people can read.

`D-K-02` **A notice is a queued row drained by the runner, never an HTTP call where the thing happened.** `AskStore.open`
runs inside the transaction that records a gate; a call there could block the worker on a socket timeout, or fail and
roll the ask back, so the system would be unable to ask a person **because Slack was down**. The enqueue is a local
INSERT inside that same transaction (a notice cannot outlive an ask that rolled back) and `Outbox.drain` never raises.
`(kind, ref)` is unique, so a restart or a graph replay cannot send the same thing twice: the database remembers, not
the process - the same reasoning as the action log's idempotency key.

`D-K-03` **The drain is last in the runner tick, and the killed path drains before its early return.** Draining first
left a gate's notice waiting for the next tick, a needless delay on the one message the feature exists to send. The kill
switch refuses *writes to the experiment system*; a notice is neither a write nor reversible harm, and a stopped system
is when a person most needs telling.

`D-K-04` **`ok: false` on an HTTP 200 is a failure** (architecture rule 7, again). Slack answers 200 for a dead token or
a missing channel, so the body decides. `invalid_auth`, `channel_not_found`, `not_in_channel` and friends are permanent
and are not retried; a 429's `Retry-After` goes straight into the backoff rather than the ladder. Six tries, then the
row is `failed` and the home page says so.

`D-K-05` **An alert's ref is a hash of the alert itself, so a replay announces it once.** A graph re-states its alerts
whenever it resumes, and a runner error recurs on every backoff. The cost is that a genuinely recurring alert is
announced once; the alternative is a channel that cries wolf after every restart, which gets muted, and a muted channel
is the actual failure mode.

`D-K-06` **A broken notifier is reported, never raised.** `notify.setup.build` returns `off`, `incomplete` or `broken`
with a reason and empty `kinds`, so nothing queues and `guardian run` starts exactly as before. The Runner card shows
the reason in red. An operator who believes Slack will tell them about a gate when a revoked token means it will not is
worse off than one with no Slack at all. `Notices.reason` carries an exception's **type** and not its message, because
that string reaches `runner_status` and the startup audit payload and nothing redacts it on that path.

`D-K-07` **An unanswered A1 is re-announced, not reminded.** `_refresh_if_old` withdraws an A1 ask at its own ttl and
the graph asks again with re-validated evidence, so the channel gets a withdrawal reply and a fresh notice roughly every
`approval_ttl_minutes`. That is correct - it is a new question about numbers that were checked again - and it means
`remind_after_minutes` mostly serves A2-A4, which do not expire. A withdrawal replies in the ask's thread and carries no
link, because there is nothing to go and do.

`D-K-08` **Step 10 verifies the token before storing it.** It used to store a bot token unverified: `cli.py` builds
`live_probes` with no Slack arguments and the poster was only wired when they were passed, so `slack_post` was always
`None` in a real run and the validator never ran. The poster now takes the token and channel as arguments, the way
`mcp_caller` takes the key (`D-I9-07` is the same shape of bug), and the step asks for the **channel id**, not the name:
`#approvals` can be renamed or repointed, `C0123ABCD` cannot. The bot token stays out of the code that formats messages
- `broker.optional` hands it over and registers the value with the redactor in the same move.

`D-K-09` **Notices have posted to a real channel; the live-mode gap that is left is not about notices.** Proving this
took two runs, because "it works" is two separate claims. Through the real `SlackSink`: an ask, a reminder and a
withdrawal, all sent first try, with both replies resolving `thread_ref` to the ask's real `ts` - that covers the token,
the channel id, threading and the wording in a real client, none of which a fake can tell you about. Through a real
`Runner.tick` on the fake world: six A1 gates opened and eight notices went out, two alerts and one per gate, `sent 8,
failed 0` - that covers the join from *a gate opens* to *a message appears*, which is the feature. What remains is a
notice raised by `guardian run` against live Flagsmith, and that is a question about the monitor and the model rather
than about notices, so it belongs to the live-mode smoke already open for the web UI, not to K.

## D-L — setup for someone else's machine, and one command that starts everything

`D-L-01` **No default target repository.** `target_repo_path` defaulted to `fixtures/demo_app`, which is not a
repository at all: it is a template folder inside this project, so `git rev-parse --show-toplevel` on it answers with
*this* project and step 7's validator rejects it. The first Enter was therefore always wrong, and would have been worse
if it had passed - a cleanup pointed at the outer repository means a model editing the guardian itself. The default is
now empty and the prompt shows a built example path for the platform instead. A hint teaches the shape; a default
answers for the person.

`D-L-02` **The web login had no setup step, because its secrets were not registered.** `SECRET_NAMES` never listed
`GITHUB_OAUTH_CLIENT_ID`, `GITHUB_OAUTH_CLIENT_SECRET` or `GUARDIAN_SESSION_SECRET`, and `SecretStore.set` refuses a
name it does not know - so no step could have stored them even if one had existed. J5 shipped a login whose only route
in was editing `.env` by hand after reading the source. All three are registered now, with a `github-login` group and a
step that generates the session secret rather than asking for it, the same reasoning as the approval secret: a person
typing 32 random characters types a weak one. Nothing is verified by calling GitHub, because an OAuth app cannot be
checked without a browser round trip through a real redirect; `guardian run` says on startup whether login came up.

`D-L-03` **`allowed_environments` is drafted from the environment the operator picked.** It was the one policy value a
clone could not discover: a new install inherited `[119158]`, one environment in one person's Flagsmith organisation, and
the gateway then refused every write without that being the stated reason. Step 9 now drafts it alongside the metrics,
holding the sandbox environment only - a target environment stays a hand edit, because widening where a write may land
is not a thing setup should do quietly.

`D-L-04` **`guardian run` turns on what is configured; it does not wait to be told.** GitHub login needed
`--auth github`, so an operator who had set up a login got a UI without one and no indication why. Login is now on
whenever the three values are present and a repository is known. Doing this silently is sound in one direction only:
turning login on *narrows* who may approve - from anyone reaching the port to owners and admins of the repository - so
it can never widen access by surprise. `--auth github` still demands it and refuses to start when it cannot work,
because someone who asked for a login must never be handed an open UI, and `--no-auth` is the way back. A half-configured
login reports which value is missing, by name, and starts without it, the same way a broken notifier does (`D-K-06`).

`D-L-05` **The demo profile offers Slack and the login.** It used to skip steps 2 to 10 wholesale, so the one install a
newcomer tries first was the one that could never tell them a gate had opened. Notices need no Flagsmith or GitHub
credential, and the fake world opens real gates: a real `Runner.tick` on it posted eight notices to a real channel
(`D-K-09`). The same holds for the login, since the UI is the same UI.

`D-L-06` **Setup prints a relative path for the secret store, and asks nothing it can answer itself.** `SecretStore.set`
reported an absolute path, so every transcript of a setup run carried the operator's home directory; it now reports the
path relative to where they are standing. Step 9 also stopped prompting for a primary metric when an experiment has only
one - rich rendered the same string as both the only choice and the default, which reads as a question with no answer.


`D-L-07` **`guardian.yaml` is not tracked.** It is per-install config - one organisation and project id, one environment
id, one Slack channel id, one local repository path - and tracking it meant a clone started holding somebody else's
install with nothing to say so, which is the same class of problem as `D-L-03` but across every field at once. It is
gitignored now, along with `policy.draft.yaml`. This is safe because `load()` has always worked with no file present
(its own docstring says so, and the whole suite passed with the file absent), and `guardian setup` writes one. What
stays tracked is `policy.yaml`, because thresholds are *approved* values that belong in review - a clone edits the live
half of it or drafts a replacement with `--only metrics`.

`D-L-08` **Setup collects credentials and the configuration to use them. It does not survey experiments.** Step 9 walked
every experiment in the environment and asked, per metric, for a kind and a criticality - on a real project that is
dozens of questions about the operator's own data, in the middle of what they ran to store a token. It is also the one
step nothing downstream waits on: `policy.yaml` already answers for the experiments it knows, and an experiment with no
entry reports `no_primary_metric` in `guardian verdicts` rather than failing quietly, so the cost of not asking is
visible in the place that would make someone ask. It is out of the default run and stays as `--only metrics`, and the
summary says it was not asked so that a step vanishing does not read as a bug. The one thing it owned that is *not* a
survey - `allowed_environments` (`D-L-03`) - moved to step 3, where the environment is chosen, so a clone still gets it.
Both steps now write through `_merge_policy_draft`, which extends `policy.draft.yaml` rather than replacing it.

## D-N — the mean metric family in the calculation engine

`D-N-01` **Two families, one ladder.** Flagsmith declares four aggregations (`count`, `sum`, `mean`,
`occurrence`); the engine judged only `occurrence`. The gap was never a missing mean - every metric's value
is already `sum/n` - it was that three pieces of arithmetic assumed that value is a *proportion*:
`wilson_lower` raises `math domain error` once `sum/n > 1`, `min_conversions_occurrence` compares a summed
quantity against 5 "conversions" and so passes trivially, and `abs_ceiling` was validated into (0,1) so a
250 ms ceiling could not be written. So `count`/`sum`/`mean` become ONE new family, `mean`, which differs
from `proportion` only in those three places. Every gate, threshold and verdict is shared: a family is a
reading of the numbers, not a second set of rules.

`D-N-02` **A computed inference is normal, not Student's t.** The ladder runs on `lift`, `ci_low`, `ci_high`
and `chance_to_win`, which Flagsmith computes. Whether it populates them for a mean metric was UNVERIFIED when
this was built - **now SETTLED, it does** (`D-N-08`). Since `sum_squares`
is already in the payload, `guardian/aggregates.py` can form the same four numbers itself. It uses the
log-ratio form the recorded occurrence payload shows (`r = value_arm / value_control`, `se_lift = r * se_log`,
`P = Phi(lift / se_lift)`) so that the approved thresholds keep their meaning across both families, and the
normal CDF rather than t: there is no scipy, and the ladder refuses any arm under 50 identities, where z and
t differ by under 3%. Revisit if `min_identities_per_variation` ever drops below ~30.

`D-N-03` **Everything new is off by default.** `supported_aggregations` defaults to `("occurrence",)` and
`allow_computed_inference` to false, so merging this changes no verdict anywhere. Widening the repo's
`policy.yaml` is a separate, human decision - the same rule every other threshold here follows. The mean
scenarios carry their own `policy_overrides`, which is also the proof that the default is inert.

`D-N-04` **A number Flagsmith sent is never replaced by one we computed.** A complete inference block always
wins, opt-in or not; ours is a fallback for its absence, not a second opinion. Each row records
`inference_source` (`flagsmith` | `guardian`), `guardian verdicts` prints `[computed by guardian]`, and the
verdict carries an info reason `inference_computed`. With the opt-in off, a mean metric lacking an inference
reports `computed_inference_disabled` naming the policy key, then blocks as before. Computing for an
*occurrence* metric is deliberately out of scope: it already works, and it would move live verdicts.

`D-N-05` **The mean scenarios are `M15..M19`, not `E15..E19`.** `sources/fixture.py` globs `E*.json` and
serves each as a live experiment, so the E set *is* the demo world that the monitor tests, the soak and
S1..S14 run over. Adding to it moved pinned counts in `test_sources` and nine `test_monitor` assertions for
no gain - under the shipped policy every mean fixture reads DATA_UNTRUSTED anyway. The verdict table reads
both sets (`verdicts.dummy_files`); the fixture source still serves only the demo world.

`D-N-06` **`ceiling_unit` instead of a third `kind`.** A mean ceiling is in the metric's own units, so the
(0,1) validation cannot simply be dropped - that check is what catches `60` typed for `0.60`. `ceiling_unit:
rate | absolute` is orthogonal to `kind` (which still decides *whether* a ceiling is active) and costs one
line of validation. A `rate` ceiling on a mean metric is refused at evaluation time with
`ceiling_unit_mismatch` rather than compared: 0.60 against a 180 ms latency breaches instantly, and a
control-side breach is SYSTEMIC_FAILURE, which outranks everything below it.

`D-N-07` **`mean_z` is 1.959963985, the exact two-sided 95% quantile, not 1.96.** Solved out of live
experiment 1542: dividing each reported interval half-width by the standard error our own formula produces
gives z = 1.959963985 to nine places for *both* arms, which is `NormalDist().inv_cdf(0.975)`. With 1.96 a
computed interval is out by ~1e-6; with the exact quantile it matches Flagsmith's to 1e-11. Small either way,
but a number the row attributes to a Flagsmith-equivalent calculation should not carry our rounding.
`wilson_z` stays 1.96: it is an approved threshold on a different interval, and moving it would move verdicts.

`D-N-08` **SETTLED live: Flagsmith reports a full inference for a mean metric, and our own arithmetic
reproduces it.** Live experiment 1542 ("lesson loading", project 56888 Development) carries metric 1613
`lesson_load_ms`, `aggregation: mean`, `direction: down`, three arms, n = 77/77/74. Recorded in
`fixtures/real/call_get_experiment{,_results,_exposures}_1542.json` and asserted by
`tests/fixtures/test_mean_live.py`. What it establishes, none of it previously verified:

* `lift`, `ci_low`, `ci_high` and `chance_to_win` are all present for both treatment arms, so the computed
  path is a fallback for an absence we have not actually seen - not the normal case.
* `sum_squares` is a genuine second moment (212,948,038 against a sum of 123,820), unlike occurrence where
  `sum_squares == sum` because a 0/1 value squared is itself.
* `metric_value` is `sum/n` (1608.05 ms), `lift` is relative, the interval is symmetric about the lift, and
  `chance_to_win` is in the metric's GOOD direction - the faster arm has 1.0, the slower 0.0328. The same
  four conventions the occurrence ladder was calibrated on, which is what makes one ladder legitimate for
  both families.
* **Our inference reproduces theirs**: lift and win probability to floating point (5e-17 and 0.0), interval
  to 1e-11. Stripping Flagsmith's inference and recomputing from the moments gives the same verdict and the
  same harmful arm.

End to end on that experiment: stale on arrival (as_of 69 minutes old, past `max_results_age_minutes`), so
`guardian refresh 1542` recomputed it (202, nothing served changed), and the ladder then read
**HARMFUL_VARIANT -> create_rollback_proposal**, harmful arm `Variant_2` - the arm 8% slower than control
with `chance_to_win` 0.0328, under the 0.05 harm bar. `Variant_1` is 26% faster with `chance_to_win` 1.0, but
harm outranks a winner, which is the ladder working. Under the shipped policy the same evidence reads
DATA_UNTRUSTED / `unsupported_aggregation`, which is `D-N-03` demonstrated on live data rather than argued.

Not done: no rollback was proposed or approved against 1542 - the run stopped at the verdict, and
`policy.yaml` was widened in memory only, so the repo's approved policy still judges occurrence alone.

`D-N-09` **`mean` APPROVED in policy.yaml for metric 1613, and verified through the normal runner.**
After `D-N-08` settled the arithmetic against live experiment 1542, the user approved widening the
approved policy: `supported_aggregations: [occurrence, mean]`, `metrics."1613": {kind: standard,
criticality: standard}`, `primary_metric_map."1542": "1613"`. `allow_computed_inference` stays **false** -
Flagsmith reports an inference for 1613, so nothing needs the computed path, and leaving it off keeps every
number on these rows Flagsmith's own.

1613 is deliberately `standard` rather than `failure_rate`: a ceiling would need `ceiling_unit: absolute`
and a number in milliseconds, and no live run has shown what an acceptable lesson load time is. Control is
at 1608 ms and the arms at 1186 and 1737, so any ceiling guessed now would decide the verdict by itself -
and a control-side breach is SYSTEMIC_FAILURE, which would mask the real harm on Variant_2.
`min_sum_mean` is left at 0, so the mean family's volume floor is effectively off; 1542's sums are five
digits so nothing is gated by it, but a real floor is still an unmade decision.

Then the whole path, not just the ladder: preflight OK (policy v2 loads with the new keys,
`allowed_environments [121707]` covers this install), `guardian refresh 1542`, and one
`guardian watch --cycles 1` over live Flagsmith with `RESULTS_SOURCE=mcp`, `GUARDIAN_MODE=dry_run`.
It evaluated all three live experiments and created **`prop_8ba080439f02`, kind ROLLBACK, HARMFUL_VARIANT,
1542** - the first proposal this system has ever produced from a mean-aggregation metric. Soak check over
that cycle: 13 reads, no write, no duplicate, audit chain intact.

**The safe state is `Variant_1`, not control.** `stats.evaluate` picks the best non-harmful arm that clears
`winner_min_win_probability` on every harmed metric, and Variant_1 is 26% faster than control with
`chance_to_win` 1.0, so rolling back to control would be worse than moving to it. The two-step plan reads:
(1) contain - set the experiment rollout to 0% (reversible), (2) end the experiment and serve Variant_1
(option 38451) to everyone (irreversible). A2/A3 wording calls that a rollback, which it is in the sense
that matters - it removes the harmful arm - but the arm it lands on is a variation.

Dry-run approval through the same ApprovalDecision JSON a person produces (no bypass): both steps logged
`PLANNED` with `dry_run=1`, `DRY_RUN_PREVIEW` in the audit trail, chain intact. Flagsmith re-read afterwards
is byte-identical to the recorded `from_state` - still `running`, `rollout_percentage` 100, split 33/33,
`rollout_decision` null. The guarantee is structural, not conventional: `gateway/core.py` returns
`WriteResult("DRY_RUN", ...)` before it ever reaches `self.backends[...].call(...)`.

Not done: the proposal stands APPROVED in dry run and was never executed live, so experiment 1542 is
untouched and still serving three arms.

`D-N-10` **Three tests had to be rewritten when `mean` was approved, which is the point of having them.**
`test_the_default_policy_judges_occurrence_only`, `test_a_mean_metric_is_refused_until_policy_names_its_aggregation`
and `test_the_shipped_policy_refuses_it` all asserted "off by default" by reading policy.yaml, so approving
`mean` contradicted them. They were conflating two different facts. Now: the **library** default is asserted
on `pol.Policy()` (what a fresh install gets, and still occurrence-only), the **gate** is asserted against an
explicitly occurrence-only policy, and the **approved** values get their own test naming 1613 and 1542 so
they cannot come or go unnoticed. `test_mean_live.py` additionally asserts that the committed policy.yaml,
with no in-memory override, reproduces the verdict the live monitor cycle produced - the configuration in
the repo is now the configuration that was tested.

`D-LAB-01` **Five experiments, one per rung, rather than five experiments that each look realistic.**
The guardian's ladder has five reachable outcomes and nothing in the project had ever driven all of them
from live data: `WINNER` and `SEVERE_HARM` came from recorded payloads of two different experiments in a
project that no longer exists, and `SYSTEMIC_FAILURE` had only ever been produced by *mutating* a policy
in a test (`test_a_production_realistic_ceiling_would_mask_the_harm_on_demo_traffic`). The lab assigns one
flag per verdict and tunes the traffic, not the thresholds, so `policy.yaml` is the shipped file in every
one of the five. `tests/fixtures/test_lab_verdicts.py` asserts the five verdicts are all different, which
is the property that would silently rot.

`D-LAB-02` **`support_ticket_opened` carries the only ceiling in the lab, and it is set BELOW control's
own bound.** That is the opposite of metric 381, whose ceiling has to sit strictly between control and the
bad variant (`test_the_381_ceiling_sits_in_the_window_that_keeps_the_harm_visible`) or the harm verdict is
masked. Here the masking IS the demonstration: control at 0.2279 with a Wilson bound of 0.2060 against a
realistic 0.05 ceiling produces `SYSTEMIC_FAILURE`, `notify_only`, HIGH and an alert — and the variant is
*slightly better* than control, which changes nothing, because the ceiling check sits above harm and
winner on the ladder. `D-I5-02` described this trap in prose; the lab makes it observable.

`D-LAB-03` **Experiment 1728 is deliberately absent from `primary_metric_map`, and a test asserts the
absence.** It declares two goal metrics, and with more than one the ladder refuses to infer a primary
(the single-metric inference added at `D-L-06` does not apply), so it reports `no_primary_metric` and can
never reach WINNER whatever its numbers do. The alternative — engineering an A/A experiment — cannot be
made reliable: under a true null the win probability is uniform, so ~10% of runs land outside
(0.05, 0.95) however large the sample. Belt and braces: its two lifts are +3.4% and −0.5%, so it would
read INCONCLUSIVE on the numbers too. `test_the_inconclusive_experiment_has_no_primary_metric_on_purpose`
exists because the obvious "fix" for a missing map entry is to add one.

`D-LAB-04` **The app's conversion calls were restructured so `keep_patterns` has something to protect.**
`cleanup.yaml` says every `track_event(` line must survive a cleanup, but the app routed all of them
through one `once(event, value)` helper — so the guard covered a single line in `flags.py` and none of the
call sites. `app.py` now has `first_time(event)` for the per-session dedupe and a literal
`flags.track_event(...)` at each conversion, and `sdk_calls` lists this app's real readers
(`read_experiment_flag`, `read_flag`, `arm`, `outcome_table`, `serve`) instead of the two names
`guardian setup` defaults to, which this app never called. A conversion metric outlives the experiment
that measured it; the config now says so in a way the cleanup validator can enforce.

`D-LAB-05` **One test file per experiment flag, with the arm logic pulled out of `app.py`.**
`tests/test_app.py` held all 13 flags in one file, so a flag's references spanned ~400 lines and
`locality_band` would have authorised an edit across the whole file — the opposite of what
`window_lines: 15` is for. Each flag now occupies one block in `app.py`, one in
`learnloop/experiments.py`, one in `knobs.py`, one line in `flags.py` and one file in `tests/`. The knob
tests assert the *margin* each verdict needs (E2's worsening under 25%, E4's over it, E3's control above
the ceiling), so a later tweak fails a named test instead of quietly moving a verdict.

`D-LAB-06` **A simulator learner costs one identity request, not eleven.** `get_experiment_flag` is
`get_identity_flags` plus `track_exposure_event`, so `flags.resolve_identity` + `flags.arm_of` send
Flagsmith exactly what the SDK method sends, with the same four guards, while resolving the identity
once. 3,000 learners took under two minutes at 16 workers; the per-call path would have been ~33,000
requests. The two names are separate from `read_experiment_flag` on purpose: the app keeps the simple
call, and `sdk_calls` still finds both.

`D-LAB-07` **`cleanup.yaml`'s test command had two independent bugs, both only visible against a real
cleanup worktree, never against the fixture/scenario suite.** `test: python -m pytest -q` failed every
`guardian cleanup` baseline with `no_tests`:

1. `python` on this machine resolves to the MSYS64 interpreter (no pytest/streamlit/flagsmith
   installed), not the one `requirements.txt` was installed into. Fixed to `py`, the launcher this
   app's own README/SETUP already use.
2. Independently, the app's `pytest.ini` already sets `addopts = -ra -q`. A command that ALSO passes
   `-q` stacks to `-qq`, and pytest 9.2.0 suppresses its final `N passed in Xs` summary line entirely
   under `-qq` - exit code stays 0, but `guardian/cleanup.py:run_checks` parses exactly that summary
   line to count tests, reads zero, and `baseline()` reports `no_tests` even though every test passed.
   Fixed by dropping the redundant `-q`: `test: py -m pytest`.

Both were verified against the live worktrees for all three already-started proposals
(`pricing_layout`, `quiz_timer`, `lesson_loading`): `py -m pytest -q` → rc 0, `passed=0 ran=0` →
`no_tests`; `py -m pytest` → rc 0, `passed=91 ran=91` → baseline passes. Fixed on `test-suite` and, as
a committed follow-up commit on each affected `guardian/cleanup-*` branch (not a dirty edit - `
generate_edits` hard-resets an unclean worktree to `base_sha` on its next run), inside each of the
three already-created worktrees so "Retry cleanup" succeeds without recreating the jobs. No guardian
code changed: this was entirely a target-repo configuration bug, the kind `cleanup.yaml`'s own header
comment warns a `test` command is required and judged on.

---

## M — concurrent cleanups and the live `guardian run` chain (2026-11-29)

`D-M-01` **Two cleanups that cross A3 at the same time produced two pull requests that each looked
verified and were not, so A3 is now a queue per target repository.** `load_job` takes `base_sha =
git.head_sha(target repo)` and the guardian never moves that HEAD, so every concurrent cleanup
branches from the SAME commit; each baseline, verification, diff, diff-hash and residual-reference
list therefore describes the pre-merge tree. "N tests passed" at A3 was evidence about branch + base,
never about branch + base + the other cleanup, and once the first PR merged the second one's whole
A3 evidence described a tree that no longer existed. This was not hypothetical: the archived live
state of 2026-11-29 holds `prop_0c8fe736c875` (quiz_timer) at PR_RAISED and `prop_0da814332652`
(pricing_layout) at PR_PENDING_APPROVAL with a third job at BASELINED, **all three on base
`86820e2799`** — one PR open and a second A3 question already waiting on the same commit. New
`guardian/cleanup_lane.py`: the first cleanup to reach A3 holds its repository's lane (states
PR_PENDING_APPROVAL and PR_RAISED), and `request_a3` returns `pr_in_flight` for every other cleanup
on that repository instead of asking. Nothing is auto-approved and nothing is merged by this; the
lane only decides which cleanup is allowed to ask.

`D-M-02` **The lane is taken when the first cleanup ASKS, not when it pushes.** Gating on PR_RAISED
alone would let two A3 questions open in the same tick, and a person answering both in a row still
gets two pull requests on one commit. PR_MERGED does **not** hold the lane: the code is in the base
branch by then, so the next cleanup can honestly build on it while the flag deletion (A4) runs
independently.

`D-M-03` **A cleanup whose base has moved is thrown away and rebuilt, never approved.**
`cleanup_lane.base_moved` compares the job's `base_sha` with the tip of the LOCAL base branch — what
`load_job` would branch from if it started now, which is the only comparison that terminates;
comparing against the remote would rebuild onto the same commit for ever on a checkout nobody has
pulled. `request_a3` and `check_a3` both check it, because the diff hash cannot: neither the worktree
nor its base pointer changes when main moves, so what a person approved still hashes the same while
no longer being what gets merged. `rebuild_on_new_base` resets our own worktree to the new tip, clears
`file_edits`, `verification_runs`, `pull_requests` and the job's artefacts, sets `base_sha` and job
status `A2_OK`, and the existing graph regenerates the edits, re-runs the repository's own checks and
asks A3 again with the new numbers. A base that has DIVERGED is left to `unrelated_base`, which
refuses: rebuilding onto an unrelated line would be worse than either.

`D-M-04` **`commit` can commit again after a rebuild.** The action log is append-only, so A2 step 102
stays "done" for ever and a rebuilt job would have been offered as a pull request with no commit on
its branch at all. Same shape as the existing worktree recreate (`D-I9-14`): its own `:again`
idempotency key, logged and audited, taken only when the step reads SKIPPED **and** the worktree head
is still `base_sha`.

`D-M-05` **A pull request closed without merging stops holding the lane.** `check_merged` now records
`pull_requests.status='CLOSED'` and `lane.holder` skips it. The proposal stays PR_RAISED, because
reopening or redoing it is a person's call — but with the lane in place, leaving it held would have
blocked every other cleanup on that repository for ever, a wedge the lane itself introduced.

`D-M-06` **`guardian run --live` could not raise its first alert at all, so the runner asks for the
recompute itself.** Results carry an `as_of` from the last recompute only, so on a real project every
experiment reads `stale_results`, every verdict is DATA_UNTRUSTED (`D-I5-04`, `D-I8-09`) and the
monitor cycles for ever over data it will not trust. `guardian refresh` fixed that when a person typed
it; a service has to do it itself. New `refresh.recompute_port` (environment key resolved from the
source, allow-list, production refusal, kill switch, audit row and `{}` body all unchanged) is built
into the live runtime as `Runtime.recompute` and called by `Runner._recompute` before each cycle,
under the new policy key `refresh_before_cycle` (default **true**; `false` is the way back to the
hand-typed command). A recompute that fails is logged and the cycle still runs — the staleness gate is
still there and will say DATA_UNTRUSTED.

`D-M-07` **Preflight now demands the two things the live chain needed and never checked.** The coder's
key: `build_coder` silently falls back to the SCRIPTED coder when `OPENROUTER_API_KEY` is absent, so a
live run started green, a person approved A2, and the cleanup then stopped at `generate_edits` with
`no_coder`. And the target repository: `load_job` answered "is it a git top level of its own, and is
it clean" only after that same A2 approval. Both are local checks, so both belong at startup with
everything else.

`D-M-08` **The base a cleanup is judged against is the one ON THE REMOTE, not the one in the
operator's checkout.** `D-M-03` compared `base_sha` with the local base branch, on the reasoning that
this is what `load_job` reads and the only comparison that terminates. That was wrong, and it failed
on the first real pair of experiments: a pull request is merged **on GitHub**, which does not move the
checkout, so the local branch sits on the commit the cleanup was built on for ever. `experiment_lab`
on 2026-11-29: local `main` stayed at `75db9d0875` while the remote went to `cdcb7e8121` carrying pull
request 1's merge; `base_moved` therefore answered None, the quiz_timer cleanup was never rebuilt, and
[pull request 2](https://github.com/dtw-code/experiment_lab/pull/2) opened against a base it had never
been verified against and conflicted on `tests/test_flags_client.py` — the file both cleanups edited.
The lane itself worked: quiz_timer's PR was raised 22 s after lesson_loading reached FLAG_DELETED, and
`CLEANUP_REBUILT` and `CLEANUP_RECOMMITTED` each fired once, so serialisation and the rebuild machinery
were sound. Only the question they asked was the wrong one.

`cleanup_lane.remote_tip` now fetches the base branch into `refs/guardian/base-<branch>` — guardian's
own ref namespace, so no branch of the operator's is touched and they never have to pull — and
`base_moved` prefers it, falling back to the local branch when there is no remote to ask. It still
terminates: a rebuild resets onto the commit returned and records it as the new `base_sha`, so the
next call compares that commit with itself. A remote that is BEHIND a local branch with unpushed
commits is not a move, because the old base must be an ancestor of the candidate.

`D-M-09` **`unrelated_base` had to learn the same thing, and exactly that much.** A cleanup rebuilt
onto the remote tip is deliberately AHEAD of the operator's local branch, which judged against the
local ref alone reads as "built on a commit that is not on main" — so the rebuild that had just made
the job correct would have wedged it. The fetched remote ref is now accepted as the base too. Being
ahead of the base is **not** in itself enough: a cleanup branched from someone's working branch is
ahead of main as well, and that is the case this gate exists to refuse
(`test_a_cleanup_branched_off_an_unrelated_branch_is_refused` pins it). What makes the rebuilt one
acceptable is that its commit is ON the remote's base branch. The rule is therefore strictly one
acceptance wider than before, so nothing that passed this gate before can fail it now.

`D-M-10` **`keep_patterns` protected prose, which made a file impossible to remove.** `cleanup.validate`
compared the multiset of every line CONTAINING a keep pattern, across the whole file, with no notion of
code versus comment. `experiment_lab`'s `tests/test_exp_pricing_layout.py` says in its own docstring that
`cleanup.yaml` protects every `track_event(` line — and that sentence alone made the file undeletable,
because removing the file removes the line. The file exists only for that experiment, so the pricing_layout
cleanup had no legal move: three attempts, all `keep_pattern_changed`, then CLEANUP_FAILED. It is a per-file
lottery — quiz_timer passed because its docstring happens not to mention the pattern. `cleanup.code_only`
now blanks comments and string literals (same length, same columns, Python only; anything else and anything
that will not tokenize is returned untouched, so their behaviour is exactly as before) and
`keep_pattern_lines` matches against that. The guard is unchanged where it matters: a call's name and
bracket are code, and all six `flags.track_event(` calls in `app.py` are still protected, while the prose
line in the same file no longer is.

`D-M-11` **A red test suite is feedback, not the end of the cleanup.** `generate_edits` retried three times
and fed the validator's problems back to the model; `verify` had no loop at all, so a single failing test
went straight to `fail()`. That is the wrong shape for this job: removing a flag invalidates assumptions in
shared tests that never name the flag, and the information needed to fix it — the exact test id — was
already sitting in `after["test"]["failed"]` and was never shown to anyone but the operator. `experiment_lab`'s
lesson_loading died this way on `tests/test_sim.py::test_a_learner_not_enrolled_produces_no_exposure_and_no_events`,
which asserts no events when nobody is enrolled and broke because `lesson_load_ms` is a product metric that
correctly outlives the flag. The test sat at lines 57-60 and the flag's own band in that file was 56-98, so
the fix was **legal and in reach** — the model simply got one shot. The repository's own checks now run
inside the existing attempt budget: green ends it, red becomes `feedback` naming the failing tests and the
worktree is reset for another go. Nothing is loosened — the validator still runs first every time, `cl.compare`
is still the judge, and the budget is the same three attempts.

Two things that had to hold while doing it. The worktree is **not** reset after the LAST attempt, because the
alert tells the operator it is kept for them to look at and a reset would wipe the one thing they were pointed
at (`test_s11_red_tests_offer_no_pr_and_keep_the_worktree` pins it). And the checks do not run twice on the
normal path: `generate_edits` records the run through the shared `_record_verification` and sets `CHECKED`,
and `verify` returns early on that status rather than running the suite again. `verify` still fails closed —
the status is only ever set after `cl.compare` came back empty, and a rebuild (`D-M-03`) clears it along with
the stored runs.

`D-M-12` **A failing test says whether a cleanup is even allowed to fix it.** A file with no reference to the
flag is untouchable by rule, so a model told only "this test fails" can spend every remaining attempt trying
to edit something it may not, and an operator cannot tell a cleanup's bug from their own. `_reach_hints` adds
one line per failing test, in the model's feedback and in the final failure message, saying whether that file
mentions the flag at all.
