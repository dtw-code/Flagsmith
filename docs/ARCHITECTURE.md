# Architecture

What the system is, how it is put together, and where to change it. [README.md](../README.md) is
the front door and [docs/RUNBOOK.md](RUNBOOK.md) is the step-by-step; this file is for planning
changes.

~11,500 lines of Python in `guardian/`, plus 674 tests. Python 3.13, LangGraph 1.2, SQLite.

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
  CLI  guardian/cli.py ---------------------------------- one process per command, no daemon
   |
  Channels  channels/cli.py . web/channel.py . channels/scripted.py
   |        (InteractionPort: notify + ask. The graphs never know which one is in use)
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
| Channel | `ScriptedChannel` | `CliChannel`, `WebChannel` |

`guardian demo run <scenario>` builds a private world per scenario under `.guardian/demo/<name>/`
and **unsets the real credentials** while it runs, so a scenario cannot reach a real service even
by mistake.

## 10. Testing, and why it is shaped this way

| Tier | Command | Cost | What it is |
| --- | --- | --- | --- |
| Fast | `pytest -q -m "unit or fixtures"` | ~1½ min, 540 tests | Every commit |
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
2. **No scheduler.** See §12 — the system is a set of commands, not a service.
3. **The web channel has no authentication** beyond CSRF and binds localhost only. Fine for one
   operator; it needs real auth before being exposed.
4. **One cleanup language pack** (Python). A pack is a `cleanup.yaml` plus the reference-finding
   rules; adding another is self-contained work.
5. **Demo-calibrated policy**: metric 381's ceiling is 0.60 where realistic is ~0.02,
   `min_runtime_hours` is 0, and `allow_unknown_srm` is true — the last is forced, because
   `srm_p_value` is null on every experiment this instance returns.
6. **Slack is not built**, by decision at I0 (`Q7`, `D-I11-05`), not by omission.

## 12. How execution actually works today

**There is no daemon and no scheduler.** Every command is one process that does a bounded amount of
work and exits. That is deliberate — the system's whole value is that it stops and asks — but it
means "run it continuously" is an external concern.

- `guardian watch --cycles N` runs **N monitor cycles** in one process, sleeping
  `poll_interval_seconds` (300s) between them, then exits. `--cycles 12` is roughly an hour.
- A cycle discovers experiments, fetches evidence, reaches a verdict and creates proposals. **It
  never applies anything** — applying needs `guardian review`, which blocks on a human.
- All state is in SQLite, so a new process picks up exactly where the last one left off. Proposals
  are deduplicated on `experiment_id|verdict|as_of` with a UNIQUE constraint behind it, so repeated
  cycles over unchanged results do not pile up duplicates.

### Adding a scheduler (asked about, not built)

**Yes, this is possible, and the architecture already fits it.** An external scheduler — Windows
Task Scheduler, cron, or a small supervisor — running `guardian watch --live --cycles 12` every
hour is the natural shape, and it needs no change to the graphs: the monitor is read-only,
idempotent across processes, and keeps all state in the database.

Four things to handle when it is built, none of them blocking:

- **No process lock exists.** SQLite is in WAL mode with a busy timeout, and the dedupe constraint
  stops duplicate proposals, so overlapping runs are unlikely to corrupt anything — but "unlikely"
  is not "designed". A lock file or a single-instance check should come with the scheduler.
- **Nothing will be applied.** The scheduler can monitor and propose around the clock; every write
  still waits for a person. That is correct behaviour, not a limitation to engineer around. If
  unattended action is ever wanted, that is a far larger decision than a scheduler.
- **Credentials must be reachable non-interactively.** The broker fails closed when a secret is
  missing and nobody can be asked, which is right — but a scheduled run needs `guardian setup`
  already completed, and it should report that failure somewhere a person looks.
- **Evidence staleness interacts with scheduling.** Results carry an `as_of` and go stale in 30
  minutes; a scheduled cycle should `refresh` before it evaluates, and refresh has a ~120-second
  per-experiment cooldown that answers 429.

The honest summary: the loop is a dozen lines and a scheduler entry. The work is in deciding what
happens when a scheduled run finds something and nobody is watching.

---

## Where things are

| Need | File |
| --- | --- |
| Why something is the way it is | `DECISIONS.md` — grep it before re-litigating |
| What the live Flagsmith calls really return | `SPIKE_FINDINGS.md` |
| Where each module came from | `INTEGRATION_MAP.md` |
| Per-milestone reports | `checkpoints/I*.md` |
| Resume point for a new session | `PROGRESS.md` |
| How to run or demo it | `docs/RUNBOOK.md` |
