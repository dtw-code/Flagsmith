# Architecture

What the system is, how it is put together, and where to change it. [README.md](../README.md) is
the front door and [docs/RUNBOOK.md](RUNBOOK.md) is the step-by-step; this file is for planning
changes.

~13,800 lines of Python in `guardian/`, plus ~800 tests. Python 3.13, LangGraph 1.2, SQLite, Starlette.

`guardian run` (section 12) is the normal way to operate it: one process that monitors, drives every proposal to its next
gate, and serves a web UI where a person answers every question.

---

## 1. What it does, in one paragraph

Flagsmith runs A/B experiments behind feature flags. Somebody has to watch the results, decide what
they mean, act on that decision, and then clean up the dead flag — and the acting part can lose
money. This system does the watching and the deciding, proposes an action with the exact plan and
the exact evidence, and then **stops** until a person approves. After approval it ends the
experiment, shifts traffic, has a model remove the flag from the codebase, raises a pull request a
person merges, and finally deletes the flag. Every irreversible step is behind a gate, and the
whole thing is built so that a crash, a lost response or a lying service cannot make it claim
something that is not true.

## 2. The spine: four phases, four gates

```
  monitor            review (A1)         cleanup (A2, A3)      you merge      finish (A4)
  ---------          -----------         ----------------      ---------      -----------
  read results   ->  approve the    ->   worktree, edits,  ->  on GitHub  ->  delete the
  decide verdict     traffic shift       tests, PR                            flag, last
  propose            (irreversible)      (A3 pushes)                          (irreversible)
```

| Gate | Guards | Irreversible | Typed phrase |
| --- | --- | --- | --- |
| **A1** | Ending the experiment and shifting traffic | Yes — `complete/` ends it *and* decides what the flag serves, in one call | `END <experiment id>` |
| **A2** | Creating a worktree and committing locally | No — nothing leaves the machine | no |
| **A3** | Pushing the branch and opening the pull request | Yes — it is public once pushed | no |
| **A4** | Deleting the flag | Yes — takes the evaluation data with it | `DELETE <flag name>` |

There is **no merge call anywhere in this codebase**. The GitHub port can read a branch, find a PR,
create a PR and read a PR. Merging is a person's job, and the absence of the capability is the
guarantee — not a policy check that could be bypassed.

## 3. Rules that shape every design decision

These are not aspirations; most of the code exists because of them.

1. **No write without an approval token** bound to the hash of the exact plan *and* the exact
   evidence that was shown. A plan that changes invalidates the approval.
2. **`GUARDIAN_MODE=dry_run` is the default**, and in dry run the gateway is built with **no write
   backend at all**. Not a disabled one — there is nothing for a write to reach.
3. **The model never decides a verdict.** `stats.py` does. The model words messages and proposes
   cleanup edits, and plain code then accepts or refuses those edits.
4. **Unverified means no action.** Anything not confirmed against the real service is marked
   `UNVERIFIED` and takes the no-action branch.
5. **No secret** in graph state, the database, logs, prompts, commits or PR text.
6. **Order of operations**: shift traffic -> clean the code -> merge and deploy -> delete the flag
   **last**.
7. **Trust the read-back, never the call's own answer.** A success response is not proof; a failure
   response is not proof either. This rule, learned at I8 and re-learned at I12 (`D-I12-01`), is
   why every irreversible step is followed by an independent read.

## 4. Layers

```
  CLI  guardian/cli.py ---------------------------------- `guardian run` is the service; the other commands are one-shot
   |
  Runner  runner/  (one worker thread: monitor when due, then each proposal via NEXT_STEP, oldest first)
   |      web/ui.py + web/auth.py  (localhost web UI, optional GitHub login) <-> pending_asks table
   |
  Channels  runner/asks.py DbChannel . channels/cli.py . web/channel.py . channels/scripted.py
   |        (InteractionPort: notify + ask. The graphs never know which one is in use)
   |        notify/  one-way Slack notices: a queued row, drained by the runner. No inbound route
   |
  Graphs  graphs/monitor.py . graphs/proposal.py . cleanup_graph.py . finish_graph.py
   |      (LangGraph state machines, checkpointed to SQLite, resumable after kill -9)
   |
  Decision  stats.py -> verdicts.py -> plans.py       policy.yaml holds every threshold
   |
  Gateway  gateway/core.py ----------------------------- THE choke point: every write goes through it
   |       approvals . token verification . plan-hash binding . environment allow-list
   |       . idempotency . kill switch . redaction
   |
  Adapters  live.py . sandbox.py . flagstore.py . git.py . github.py   (swappable: fake <-> real)
   |
  Store  store/db.py . store/audit.py   SQLite, WAL, append-only action log, hash-chained audit
```

### The gateway is the only way out
Nothing calls Flagsmith, git or GitHub directly. `Gateway.write()` takes a **plan** and a **step
number** — never a tool name and arguments from the caller — and before it executes anything it:

- maps `(backend, tool)` to the gate that must have approved it (`gateway/core.py:30`);
- refuses if **any** step of the plan names a forbidden environment, not just this one;
- injects environment keys at call time, so no key ever sits in a plan, its hash, graph state or
  the database;
- verifies the approval token against the plan hash, the evidence hash and the step number;
- checks the idempotency key `proposal_id:step_no` — a step that already succeeded returns
  `SKIPPED` without calling, and a step that started without recording an outcome raises
  `NeedsReconcile`, so the caller must read live state before retrying;
- refuses everything while the kill-switch file exists.

**If you are adding a capability that changes something, you add a row to that gate map.** There is
no other way in, and that is the design.

## 5. The decision model

`stats.py` is a ladder, evaluated in order, and the order is the point: integrity before effect
size.

| Row | Verdict | Meaning |
| --- | --- | --- |
| 1 | `DATA_UNTRUSTED` | Gates G1–G5: stale results, sample-ratio mismatch, too few identities, excluded identities too high or growing, or direction semantics that disagree |
| 3 | `SYSTEMIC_FAILURE` | **Control itself** breaches an absolute ceiling — the problem is not the variant. `notify_only`; never a proposal |
| 4–6 | `HARMFUL_VARIANT` / `SEVERE_HARM` | A variant is worse. Severe adds a confidence interval below zero and a minimum relative worsening |
| 7–8 | `WINNER` / `WINNER_BORDERLINE` | Primary goal metric only, and only with a `primary_metric_map` entry |

Two facts that cost real time to establish and are pinned by tests:

- **`chance_to_win` is in the metric's GOOD direction** (`D-I4-04`), while **`lift` is the raw
  relative change** — so they disagree in sign on every "lower is better" metric (`D-I4-05`).
  `stats.normalise` is the only place that reconciles them. Do not reconcile it anywhere else.
- **A new experiment needs a `primary_metric_map` entry** or it can never reach `WINNER`, however
  good its numbers are. `tests/unit/test_policy_live.py` fails if a live experiment lacks one.

Every threshold lives in `policy.yaml` and the loader **refuses unknown keys**, so a typo is an
error rather than a silently ignored setting. Criticality is declared per metric by a person, never
guessed from a name.

## 6. Durability: how it survives a crash

Three mechanisms, independent on purpose.

1. **LangGraph checkpoints** (`.guardian/checkpoints.db`) hold graph position. Re-running the same
   command resumes at the node where it stopped, including mid-interrupt at an approval.
2. **The action log** (`action_log`, append-only, enforced by SQLite triggers) holds what was
   actually called, keyed by `proposal_id:step_no`. This is what makes a write idempotent across
   *processes*, not just within a run.
3. **Read-back and reconcile.** A step that started without an outcome is not retried blindly: the
   caller reads live state, and if the effect is already present the step is reconciled — recorded
   as succeeded, with no second call.

Open questions to a person are state too: the `pending_asks` table (§12) survives a restart, so a kill in the middle of
an approval loses nothing and creates no second ask.

The audit log (`audit_events`) is hash-chained — each row carries the previous row's hash — so
`guardian audit verify` detects tampering, and scenario S14 proves it does.

**State a graph needs lives in the database, not beside it.** I10 learned this the hard way: the
cleanup job's verification artefacts were files, they vanished, and an approved commit became
unpublishable (`D-I10-02`). If you add state, add a table.

## 7. The proposal lifecycle

`store/db.py:30` holds the transition table and **enforces it** — an illegal transition raises
rather than being written.

```
PENDING_APPROVAL -A1-> APPROVED -> ENDING -> SHIFTING -> APPLIED -> VERIFIED
                                              \-> PARTIAL -/
VERIFIED -> CLEANUP_OFFERED -A2-> CLEANUP_RUNNING -> PR_PENDING_APPROVAL -A3-> PR_RAISED
         -> (you merge) -> PR_MERGED -A4-> FLAG_DELETED
```

Side exits: `REJECTED`, `SUPERSEDED` (the evidence moved after you were shown it), `EXPIRED`,
`PARTIAL` (says what is done and what is not), `FAILED`, `CLEANUP_FAILED`.

One asymmetry worth knowing: `CLEANUP_FAILED -> CLEANUP_OFFERED` is allowed, so a failed *code*
cleanup is retryable — the traffic shift is already verified and the flag already serves the safe
state, so a bad worktree must not permanently block a flag from ever being cleaned. `FAILED` stays
terminal for a failed *rollout*, which must never reach cleanup (`D-I9-09`).

## 8. The cleanup: policing a model's output

This is the only place a model touches code, and it is the most defended part of the system.

0. **Readiness, before the model sees anything.** The target must configure a `test` command and
   that suite must collect at least one test, or the job is refused as `no_test_command` /
   `no_tests` with nothing edited (`D-I12-05`). Lint and build cannot tell whether behaviour
   changed, so a repository without tests is not one a model may be let loose on. Pre-existing red
   tests are fine — `compare` objects only to *new* failures. See
   [TEST_READINESS_PROMPT.md](TEST_READINESS_PROMPT.md).
1. **Baseline first.** The target repo's own lint, build and test commands run in a fresh git
   worktree *before* any edit. If nothing is configured, or the worktree is missing, it refuses —
   a cleanup that cannot be verified must never read as green (`D-I9-14`).
2. **The model proposes; `cleanup.validate` disposes.** Edits are refused for falling outside the
   span the flag occupies plus a window (locality), for touching another flag's reads, for changing
   anything matching `keep_patterns` (conversion tracking must survive), for breaking the parse, for
   looking like a secret, or for exceeding a size budget derived from the number of references.
3. **Residual references.** Code that still reads the flag blocks; mentions in comments and
   docstrings are reported, not edited — rewriting prose is not cleanup (`D-I9-15`).
4. **Only the recorded edits are committed.** A test run writes into the worktree, and `git add -A`
   would sweep that into an approved commit, so everything that is not a recorded edit is put back
   first (`D-I10-03`).
5. **The diff shown at A3 is the diff that gets pushed**, bound by hash to the approval.
6. **The pull request states the test counts before and after**, parsed from the runner's own
   output by plain code in a worktree the model cannot reach, with a bold warning when fewer tests
   pass than before (`D-I12-05`). A coder model is never the source of the evidence used to judge
   its own diff.

**Known gap, `D-I9-16`** — see §11.

## 9. Fake, sandbox, live

Every external dependency has a fake exercised by the same code path, which is why the scenario
suite can prove behaviour without credentials.

| Piece | Fake | Real |
| --- | --- | --- |
| Results | `fixtures/dummy/*.json`, shaped from recorded real payloads | `RESULTS_SOURCE=mcp` |
| Flag state, probe | `FakeFlagStore` — models drafts, versions, publishing | sandbox `guardian_demo_*` flags, or live |
| Ending an experiment | simulated, labelled SIMULATED | Management API `complete/` |
| GitHub | local bare repo plus a record of the `gh` command | `GITHUB_MODE=real` plus a fine-grained token |
| Cleanup model | `ScriptedCoder` | OpenRouter |
| Channel | `ScriptedChannel` | `CliChannel`, `WebChannel` (blocking, `--web`), `DbChannel` + web UI (`guardian run`) |
| Slack notices | `RecordingSink` | `SlackSink` (`slack.enabled`, plus `SLACK_BOT_TOKEN`) |

`guardian demo run <scenario>` builds a private world per scenario under `.guardian/demo/<name>/`
and **unsets the real credentials** while it runs, so a scenario cannot reach a real service even
by mistake.

## 10. Testing, and why it is shaped this way

| Tier | Command | Cost | What it is |
| --- | --- | --- | --- |
| Fast | `pytest -q -m "unit or fixtures"` | ~2 min, 570 tests | Every commit |
| Scenarios | `guardian demo run all` | ~2 min, 14 scenarios / 60 checks | **The real behavioural lock** |
| Slow | `pytest -q -m slow -n 4 --dist loadfile` | ~10–14 min, 134 tests | Before a checkpoint. Real processes, real worktrees |
| Chaos | `guardian demo chaos` | ~4 min | Faults plus 15 invariants |

Three things that are counter-intuitive and are settled:

- **`tests/fixtures/test_scenarios.py` does not cover S1–S14** despite its name — it parametrises
  six of them. The full lock is `guardian demo run all` (`D-I1-05`).
- **Parallelism beyond `-n 4` does not help.** What the slow tests contend on is process creation,
  which is the very thing they do; `-n 8` is flaky with `WinError 5` (`D-I2-09`).
- **Chaos finds what tests do not.** The finish-path invariants were added at I12 and found a real
  bug on their first pass. Four milestones running, exercising the system for real or breaking it
  on purpose found bugs that a green test suite had not.

## 11. Known gaps and where to start

Ordered by what I would fix first.

1. **`D-I9-16` — coverage loss does not block.** `cleanup.compare` checks for *new failures* and for
   *no tests at all*, so a cleanup that turns 12 passing tests into 2 passing and 8 skipped reads
   green. That really happened on the live run. Since I12 it is **measured and reported** — the PR
   body and the A3 gate both name the drop in bold (`D-I12-05`) — but it is not refused. Making it
   blocking is a one-line change in `compare`; the reason it has not been made is that the choice
   between blocking and warning is a judgement call, and that call is the operator's.
2. **Results are not refreshed before each runner cycle.** `guardian run` (§12) monitors continuously but does not call
   `refresh`, so `stale_results` can produce `DATA_UNTRUSTED` while events are in fact arriving. Run `guardian refresh` or wire it in.
3. **GitHub login is untested against github.com** (`D-J-11`), and the runner's crash tests cover A1 and the apply only.
4. **One cleanup language pack** (Python). A pack is a `cleanup.yaml` plus the reference-finding
   rules; adding another is self-contained work.
5. **Demo-calibrated policy**: metric 381's ceiling is 0.60 where realistic is ~0.02,
   `min_runtime_hours` is 0, and `allow_unknown_srm` is true — the last is forced, because
   `srm_p_value` is null on every experiment this instance returns.
6. **Slack notices have posted to a real channel, but not from a live `guardian run`.** The token,
   the channel, the wording and threading are proved live, as is a real `Runner.tick` on the fake
   world (`D-K-01..09`). A notice raised while running against live Flagsmith is part of the
   live-mode smoke that is still open. Approval *from* Slack stays declined: there is no inbound
   route, which is what keeps "nothing is ever auto-approved" true by construction.
7. **The kill-switch toggle and a blocked runner do not notify.** The toggle is a web route and the
   UI holds no outbox; `blocked` happens before the runtime exists, so there is no sink yet.

## 12. How execution works: `guardian run`

`guardian run` is one process with three parts. The older one-shot commands (`watch`, `review`, `cleanup`, `finish`)
still exist, call the same graph entry points, and the scenario suite uses them.

```
 guardian run
   |-- startup: preflight (mode, source, credential NAMES, kill switch, policy) -> instance lock
   |-- web server (Starlette, localhost)  <-->  browser
   |       reads: proposals, experiments, trace, open asks     writes: an answer to an ask, the kill switch
   '-- runner (one worker thread)
           tick: monitor cycle if due -> for each proposal, oldest first: NEXT_STEP[state] -> resume that graph
                 graph reaches a gate -> DbChannel records a pending ask -> runner moves on
                 person answers in the UI -> next tick resumes the graph from its checkpoint
```

### The runner (`guardian/runner/`)

- **`nextstep.py`** — `NEXT_STEP` maps every proposal state to the graph to resume (`review`, `cleanup`, `finish`) or to
  nothing. It is derived from `db.STATES` and a unit test fails if a state is missing, so a new state forces a decision.
  `CLEANUP_FAILED` maps to nothing: retrying a failed cleanup is a person's call, never a loop. `PR_RAISED` runs the finish
  graph, whose first node is a read-only merge check (every 120 s); there is still no merge capability.
- **`loop.py`** — one worker, proposals strictly one at a time (no SQLite writer contention). A proposal with an open ask
  is skipped; a graph that errors is audited (`RUNNER_ERROR`), shown on the home page and retried with a capped backoff.
  While the kill switch exists the monitor still reads but nothing is driven. Status lives in the `runner_status` table.
- **`asks.py`** — the **`pending_asks`** table and `DbChannel`. The graphs already pause with `interrupt()` and checkpoint;
  only the old driver blocked in `channel.ask`. `DbChannel.ask` records the question and raises `Waiting` (an `Abort`),
  which the driver already treats as "nothing decided, state kept". So **no graph, the gateway or `review.py` changed**.
- **`lock.py`, `preflight.py`, `service.py`** — one instance per database (pid + heartbeat, a dead owner's lock is taken over);
  preflight prints and shows mode, source, target, credential names (never values), kill switch and policy, and if a needed
  credential is missing the UI starts with a red banner and the runner does not.

### How an ask is answered

1. The row holds exactly what the person sees (the graph's ApprovalRequest: plan steps, evidence, A3 diff, hashes).
   One open ask per (proposal, gate) is enforced by a unique index.
2. `AskStore.answer` re-checks on the server: the ask is still `open`; for A1 the plan and evidence hashes still equal the
   proposal's (else the ask is withdrawn and the person must look again); the typed phrase matches (`END <experiment id>`,
   `DELETE <flag>`); and, at A3, the coverage-loss box is ticked when fewer tests pass than before (`D-I9-16`).
3. It then builds the same channel-neutral decision the terminal would (`web.channel.build_decision`, shared with the
   blocking channel, so hashes never come from the browser). **It mints nothing**: the gate in the graph mints the token as always.
4. Double submit is a no-op. An answer is marked consumed only after the drive returns, so a crash in between replays the
   same decision into a replay-safe graph rather than losing it. An answer the graph rejects becomes a fresh question with the reason.
5. An ask whose proposal left the gate's state (superseded, expired, rejected) is withdrawn and disappears. An A1 ask older than
   its own `ttl_minutes` is withdrawn and its graph restarted, so the person approves re-validated evidence. **Nothing is ever
   auto-approved**; with nobody watching, a proposal waits at its gate and the home page shows how long.

### The web UI (`guardian/web/ui.py`)

Server rendered HTML, no JS framework or build step. **Home** (open asks first, runner status and errors, DRY RUN / LIVE
banner, kill switch), **Experiments** (verdict, whether the data is trusted and which gate failed, the deterministic reasons
beside the worded message, stored metric numbers), **Proposals** (lifecycle strip, what each is waiting for, PR link), **Trace**
(`audit_events` merged with `action_log`, newest first, filter by proposal and actor, gateway calls with step and
SIMULATED/real, audit-chain indicator). Times show the operator's local clock with the UTC offset; the raw ISO is the tooltip.
The kill switch creates or removes the file the gateway already honours, both audited. Every state-changing route calls `_guard`:
`require_owner`, Host and Origin checks, CSRF token, then `current_approver()`; a test fails if a POST route skips it.

### Login (`guardian/web/auth.py`, configured rather than flagged)

**On whenever it is configured** - the three `GITHUB_OAUTH_*`/session values plus a known repository - because
`guardian run` is meant to be the only command typed (`D-L-04`). Doing that silently is sound in one direction
only: login *narrows* who may approve, from anyone reaching the port to owners and admins of the repository, so it
cannot widen access by surprise. `--auth github` demands it and refuses to start when it cannot work; `--no-auth`
returns to the local-operator UI; a half-configured login names the missing value and starts without it, like a
broken notifier (`D-K-06`). `guardian setup --only github-login` collects it and generates the session secret.

Off, the UI is localhost only (`answered_by` is `local-operator`). On: OAuth web flow, and only a user whose own token
sees `permissions.admin` on the target repository gets a session (HMAC-signed, expiring, HttpOnly cookie). The user's token is
used for two reads and discarded. A middleware gates every route except `/login` and `/auth/*`; the GitHub login becomes
`answered_by`, the approval actor (`human:<login>`) and the kill-switch audit actor. A non-local `--host` without login is
refused, and a login config with a missing secret fails closed before anything listens. Only exercised against a fake GitHub
API so far (`D-J-11`).

### Notices (`guardian/notify/`, `slack.enabled`)

Off by default. On, a message goes out when a gate opens, when a graph raises an alert and when the runner errors; the
person reads it and answers in the web UI. **There is no inbound route**, so Slack cannot approve, reject or defer
anything, and no message carries a token, hash, typed phrase or diff - only public facts about the experiment and a plain
`{public_url}/asks/<id>` link that still meets login, Host, Origin and CSRF.

A notice is a row in `outbound_notices`, enqueued inside the transaction that recorded the gate and drained last in the
runner tick, so a Slack outage can never block or fail a graph (`D-K-02`). `(kind, ref)` is unique, which is what makes a
restart or a graph replay post nothing twice.

**Retries**, from `outbox._failed`: a failed send waits 30s, 60s, 120s, 240s, 480s - six attempts over about 15 minutes,
then the row is `failed` for good, audited as `NOTICE_FAILED` and counted in red on the Runner card. Nothing retries a
`failed` row; it is a dead letter, not a queue that quietly grows. Two things cut that short: a dead token or an
uninvited bot is a `PermanentError` and fails on the **first** attempt, because retrying it for 15 minutes reaches the
same answer; and a 429 waits exactly as long as `Retry-After` says (60s if the header is absent), which replaces the
backoff slot rather than adding to it and does not reset the attempt count. An unexpected exception is treated as
transient, so a bug in the sink backs off rather than losing the notice. `next_try_at` is a due time, not a timer: the
drain runs once per tick, capped at 20 notices so a burst cannot starve the proposal passes, and a notice that comes due
while `guardian run` is stopped goes out on the next tick after startup - which is the whole point of a row over an
inline call. A withdrawal replies in the ask's own thread, and one reminder follows an ask that waits longer
than `remind_after_minutes` - though an unanswered A1 is withdrawn and re-announced at its ttl instead (`D-K-07`). A
notifier that cannot work says why on the Runner card rather than failing quietly.

### Still true, and still the point

- Every write goes through `Gateway.write`; the UI and the runner never call Flagsmith, git or GitHub.
- No merge capability, no auto-approve, no "approve all". `GUARDIAN_MODE=dry_run` stays the default and has no write backend,
  so in dry run a proposal ends at `APPROVED` with the preview recorded.
- No inbound notification route either: Slack can tell a person a gate is open and nothing more.
- **Not built**: the results `refresh` before each cycle (evidence goes stale in 30 min; the cooldown answers 429), chaos for
  A2-A4 under `guardian run` and inside `guardian demo chaos` (the runner is killed at eight A1/apply nodes in
  `tests/fixtures/test_runner_crash.py`), and live-mode smoke testing of the UI and of a Slack notice
  raised by `guardian run` itself (the sink and the wording have posted to a real channel).

---

## Where things are

| Need | File |
| --- | --- |
| Why something is the way it is | `docs/dev/DECISIONS.md` — grep it before re-litigating |
| What the live Flagsmith calls really return | `SPIKE_FINDINGS.md` |
| Where each module came from | `INTEGRATION_MAP.md` |
| Per-milestone reports | `docs/dev/checkpoints/*.md` |
| Resume point for a new session | `docs/dev/PROGRESS.md` |
| The service, asks and web UI | `guardian/runner/`, `guardian/web/ui.py`, `guardian/web/auth.py`; rulings `D-J-01..11` |
| Slack notices | `guardian/notify/`; rulings `D-K-01..09` |
| How to run or demo it | `docs/RUNBOOK.md` |
