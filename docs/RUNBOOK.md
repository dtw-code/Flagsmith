# Runbook

Step by step, start to finish. The [README](../README.md) is the front door; this is the walkthrough.

Two ways to run it. **Path A** is the fake world: safe, repeatable, nothing real is
touched, about ten minutes. **Path B** is the live path against real Flagsmith and real GitHub, and
parts of it cannot be undone.

Run everything from the project folder. `py` below means `.venv\Scripts\python.exe`.

---

## Path A — the fake world (start here)

Nothing in this path can reach a real service: `guardian demo` builds a private world per scenario
under `.guardian/demo/<name>/` with its own database, a fake flag store, a throwaway git repository
and a local bare repo standing in for GitHub, and it unsets the real credentials while it runs.

### A0. Is it set up?
```powershell
.venv\Scripts\python.exe -m guardian doctor --fixtures
```
You need only `APPROVAL_HMAC_SECRET` for this path. If it is missing, run `guardian setup` and skip
every step but the approval secret.

### A1. The whole decision surface in one command (~2 min)
```powershell
.venv\Scripts\python.exe -m guardian demo run all
```
14 scenarios, 60 checks. This is the real lock on behaviour — `pytest` does **not** cover S1–S14
(`D-I1-05`). If you show one thing, show this.

### A2. One scenario, with you as the approver
```powershell
.venv\Scripts\python.exe -m guardian demo run S4 --interactive
```
S4 is the interesting one: a critical metric, a genuinely harmful variant. You see the alert, then
the approval request with the exact plan, and nothing moves until you type the confirmation.
Try rejecting it — S8 is the scenario that proves rejecting changes nothing.

### A3. Drive it by hand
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
Then `cleanup <id>` (A2 the working copy, A3 the pull request),
`github fake-merge 1` — which stands in for **you** merging, because this code has no merge call —
and `finish <id>` (A4, typed `DELETE <flag>`).

Add `--web` to `review`, `cleanup` or `finish` to take the same approval in a browser on
`http://127.0.0.1:8765/` instead of the terminal.

`guardian fixtures reset` puts the world back to the start.

### A4. Show that it survives things going wrong (~4 min)
```powershell
.venv\Scripts\python.exe -m guardian demo chaos --runs 30 --seed 1
```
Read the **"where the fault left it"** column, not the final one. A lying probe and a kill switch
stop at `PARTIAL` rather than claiming success; a silent no-op and an expired approval stay there,
because no machine should clear them. The same seed replays the same faults.

### A5. The paper trail
```powershell
.venv\Scripts\python.exe -m guardian audit show --proposal <id>
```
```powershell
.venv\Scripts\python.exe -m guardian audit verify
```
Every evidence snapshot, verdict, approval, write and verification, hash-chained. `audit verify`
detects tampering. `audit show --experiment <id>` answers the harder question: *why did this
experiment produce no proposal?*

---

## Path B — the live path

Real Flagsmith, real GitHub. Three steps here cannot be undone: ending an experiment, pushing a
branch and opening a pull request, and deleting a flag.

### B0. What you need
- `guardian setup` completed for **flagsmith**, **approval**, and — for the pull request — **github**
  with a fine-grained token scoped to one repository (Contents: read and write, Pull requests: read
  and write). `guardian setup --check` lists what is present by name.
- A target repository on disk whose `cleanup.yaml` names its lint, build and test commands, and a
  test suite that actually fails when the code is wrong. **If it has no tests, stop here**: run the
  prompt in [TEST_READINESS_PROMPT.md](TEST_READINESS_PROMPT.md) on that repository once, with any
  coding agent, and merge the result. `guardian cleanup` refuses a repository with no test command
  or an empty suite, because a cleanup it cannot verify must never read as green.
- `GUARDIAN_MODE=live`, `RESULTS_SOURCE=mcp`, and `GITHUB_MODE=real` only when you mean it.

### B1. Create the experiment — this part is yours
The agent never creates experiments. In the Flagsmith UI, on the Development environment:

1. A multivariate flag named `guardian_demo_*`.
2. An experiment on it with a control and at least one variant.
3. **A `primary_metric_map` entry in `policy.yaml` for that experiment**, or it can never reach
   WINNER however good its numbers are. `tests/unit/test_policy_live.py` fails if a live experiment
   has no entry — that test is the reminder.
4. Traffic. `guardian sim --feature NAME --event NAME --users N` generates identity evaluations;
   `guardian sim --list-metrics` prints the event string each metric actually wants (the
   `definition.event`, not the display name).

### B2. Read it, before deciding anything
```powershell
$env:RESULTS_SOURCE="mcp"; .venv\Scripts\python.exe -m guardian report
```
Read-only, and it reaches no verdict — just the raw numbers, so you can compare them against the
Flagsmith UI yourself before trusting anything downstream.

### B3. Refresh, or the verdict is DATA_UNTRUSTED
```powershell
.venv\Scripts\python.exe -m guardian refresh <experiment id>
```
Results carry an `as_of` from the last recompute. Stale evidence reads DATA_UNTRUSTED, which is
correct behaviour and not a bug (`D-I5-04`, `D-I8-09`). A 429 is a ~120-second per-experiment
cooldown, not a failure. Evidence goes stale after 30 minutes and the gate re-checks before it
writes, so refresh immediately before a review.

**`guardian run` does this for you.** It asks for the recompute before every cycle, so this step is
only for driving the path by hand. Turn it off with `refresh_before_cycle: false` in `policy.yaml`
and you are back to typing the command (`D-M-06`).

### B4. The verdict, and the numbers behind it
```powershell
.venv\Scripts\python.exe -m guardian verdicts --live --detail
```
`--detail` shows the thresholds, the Wilson bounds and the ceiling each rate was compared against.
A threshold nobody can point at in that output is a threshold nobody has approved.

### B5. Monitor, then approve — the first irreversible step
```powershell
.venv\Scripts\python.exe -m guardian watch --live --cycles 1
```
```powershell
.venv\Scripts\python.exe -m guardian review <id> --web
```
Approving A1 calls `complete/`, which ends the experiment **and** decides what the flag serves, in
one irreversible call. The graph then reads the state back and probes real identities before it
claims VERIFIED. An experiment cannot be ended twice.

### B6. Cleanup, and the pull request
```powershell
.venv\Scripts\python.exe -m guardian cleanup <id>
```
A2 creates a git worktree and runs the target repo's own lint, build and tests as a **baseline**
before any edit. The model proposes edits; plain code then accepts or refuses them on locality, on
other flags, on `keep_patterns` (conversion tracking must survive), on syntax and on size. Only the
recorded edits are committed — a test run's byproducts are put back first (`D-I10-03`).

A3 shows you the exact diff. Approving pushes the branch and opens the pull request, and verifies
against GitHub that the pull request points at the commit you approved. **It never merges.**

**One pull request per repository at a time.** Several experiments can finish together, and every
cleanup branches from the same commit, so two of them verified in isolation say nothing about the two
merged. The first to reach A3 holds the repository; the others wait (the proposals view says which one
they are waiting for) and, once it lands and you pull, each is **thrown away and rebuilt** on the new
tip so its diff and its test numbers are about the tree it actually merges into. Expect a second
A2/A3 pair for a cleanup that waited: that is the rebuild, not a repeat (`D-M-01..04`).

### B7. You merge, and you deploy
By hand, on GitHub. Deploy before the next step: an instance still running the old code will read a
flag that no longer exists and fall back to its default.

### B8. Delete the flag — last, and permanent
```powershell
.venv\Scripts\python.exe -m guardian finish <id>
```
It refuses unless GitHub says the pull request is merged, then fetches the merged branch and scans
it itself: if any code still reads the flag, the flag stays. Then A4, with a typed
`DELETE <flag name>`. This removes the flag's experiment history and evaluation data and cannot be
undone, and the deletion is confirmed by listing the project's features afterwards — "the call
succeeded" is not accepted as proof.

---

## If something goes wrong

| What you see | What it means |
| --- | --- |
| `DATA_UNTRUSTED` | Almost always stale results. `guardian refresh <id>`, then look again (`D-I5-04`) |
| `stale_results` on refresh, HTTP 429 | A ~120-second per-experiment cooldown. Wait |
| `approval_expired` | The approval outlived `approval_ttl_minutes`. Ask again; nothing was written |
| `SUPERSEDED` | The evidence moved after you were shown it. Correct: re-read and decide again |
| `PARTIAL` | Some steps ran, some did not, and it says which. Run the same command again — nothing is written twice |
| `head_mismatch` | GitHub's pull request does not point at the commit that was approved. Nothing merged; look at it by hand |
| `target_mismatch` | The flag named in the delete plan is gone or was recreated under a new id. Nothing deleted (`D-I10-01`) |
| `MissingSecret` | A credential is not configured. `guardian setup --only <step>` |
| The process died | Run the same command again. Every write is idempotent on `proposal_id:step_no`, and a step that started without recording an outcome is reconciled against live state before anything is retried |

A hard stop for everything: create the kill-switch file (`.guardian_stop` by default). The gateway
refuses every write while it exists.
