# Experiment Guardian

**An A/B experiment ran. Now what?** Somebody has to read the numbers, decide whether the new
variation actually won, roll it out or pull it back, then delete the dead feature flag and rip the
leftover `if flag_on:` branches out of the code. In most teams that last part never happens. The
flags pile up for years.

Experiment Guardian does that whole chore for you — and asks your permission before every single
step that changes anything.

```
   watch the experiment   →   you approve   →   roll out / roll back
   find the dead flag     →   you approve   →   edit the code, run your tests
   open a pull request    →   you approve   →   you merge it yourself
   delete the flag        →   you approve   →   gone, for good
```

It never merges your pull request. It never approves itself. It cannot touch Production.

---

## Why it's different from "an AI agent that does it for you"

The scary part of handing this to an LLM is that a model can be confidently wrong about statistics
and about your code. So the model isn't allowed to decide anything here:

| Job | Who does it |
| --- | --- |
| Did the variation win? | **Plain Python.** Wilson confidence bounds, sample-size floors, data-freshness gates — in `guardian/stats.py`. No model involved, ever. |
| What should we do about it? | **Plain Python**, a fixed decision ladder with thresholds you write down in `policy.yaml`. |
| Writing the cleanup code edit | A model — it's good at this. |
| Is that edit acceptable? | **Plain Python**, by running *your repository's own tests* before and after the edit and comparing. A model's opinion of its own diff counts for nothing. |
| Explaining it to you in English | A model, for wording only. |

Every action that changes the outside world needs an approval token that is cryptographically bound
to the exact plan and the exact evidence you were shown. If the numbers move while you're thinking,
your approval stops being valid and you get asked again.

## It has actually been run for real

Not a demo of a demo. Three experiments have gone the whole way — verdict, approval, traffic shift,
model-written cleanup, a real pull request merged by a person, and the flag deleted — on a real
Flagsmith project and a real GitHub repository. The first one, in detail:

- **A real experiment really ended.** Experiment 661, `payment_failure_guard`, a harmful variant. Ended live via the Flagsmith Management API; 20 of 20 probed users were then served `control`.
- **A model wrote the cleanup, code policed it.** `app.py`, +7 −89 lines: the dead branch and the flag read gone, the conversion tracking kept, lint and build green.
- **A real pull request** — [dtw-code/Flagsmith_dummy#1](https://github.com/dtw-code/Flagsmith_dummy/pull/1) — opened only after approval, and **merged by a human**. This codebase has no merge call in it.
- **The flag was really deleted**, after the merge, behind a typed confirmation, and confirmed gone by re-listing the project's features.

Then two more pairs of live experiments, run concurrently, because two cleanups racing each other is
where this gets genuinely hard. `lesson_loading` and `quiz_timer` each reached a deleted flag. Two
others failed and are worth reading about more than the successes: one hit a protection rule that had
no legal move left, and one produced a correct diff that broke a neighbouring test and never got a
second attempt. Both are written up, neither is papered over.

Running it for real is what found the bugs worth finding — the concurrency problem among them, where
two pull requests each showed a person "tests passed" about a tree that no longer existed. Every one
is recorded in [docs/dev/DECISIONS.md](docs/dev/DECISIONS.md), with the live evidence in
[docs/dev/checkpoints/](docs/dev/checkpoints/).

---

## Try it in 2 minutes, with no credentials at all

There's a complete fake world built in: fake experiment data, a fake flag store, a throwaway git
repo, a local stand-in for GitHub. Nothing can reach the internet during it.

```powershell
python -m venv .venv
```

```powershell
.venv\Scripts\python.exe -m pip install -r requirements.txt
```

```powershell
.venv\Scripts\python.exe -m guardian demo run all
```

That drives 14 scenarios through the real decision graphs and checks 60 conditions — a winner found,
a bad variant rolled back, seven situations that must *not* produce a proposal, rejections changing
nothing, a `kill -9` mid-write and a clean resume. If it prints `14/14`, the whole machine works on
your machine.

Want to be the approver yourself? `demo run S4 --interactive` and it will stop and ask you.

---

## Running it for real: three commands

Once the virtual environment above exists, this is the whole thing.

### 1. Set up

```powershell
.venv\Scripts\python.exe -m guardian setup
```

A wizard. It asks for one credential at a time, explains **why** it needs each one, hides what you
type, and **checks every value with a real API call** before saving it. Every step is skippable —
skipping one disables only its own feature, and the summary at the end tells you exactly what you
just turned off.

Pick the `live` profile when it asks for one. See [the key list below](#the-keys-youll-need).

### 2. Refresh the numbers

```powershell
.venv\Scripts\python.exe -m guardian refresh
```

Flagsmith computes experiment results in batches, so what the API hands you can be hours old. Stale
data is treated as untrusted here and produces no decision at all — which is correct, but looks like
nothing is happening. This asks Flagsmith to recompute, and then the verdicts mean something. It
changes nothing a user sees, so it needs no approval.

### 3. Run it

```powershell
.venv\Scripts\python.exe -m guardian run --live
```

One long-running process. It monitors your experiments, pushes every proposal to its next gate, and
serves the web UI where you answer. It stops at every gate and waits for a human. Press Ctrl-C any
time; a crash mid-step is safe — run the same command again and it continues without repeating a
write.

Before it starts anything it prints a preflight — the mode, the target, every check it ran, and one
line each for the login and the Slack notifier. A wrong token shows up here rather than as silence
three hours later. It looks like this (your ids, repo and checks will differ):

```
mode    LIVE   <-- approvals WRITE to the real service
source  mcp   target: Flagsmith project 56888, repo C:/code/my-app
kill switch: off
  [ok] policy: policy.yaml v2 loaded, no unknown keys
  [ok] mode: LIVE: approvals write to the real service
  [ok] environments: allowed_environments [121707] covers this install's environment(s) [121707]
  [ok] recompute: results are recomputed before each cycle
  [ok] target repo: my-app on branch main
  [ok] github: REAL: pull requests are opened on github.com/you/my-app
  [ok] credentials: present: APPROVAL_HMAC_SECRET, FLAGSMITH_API_KEY, ...
login   GitHub: only owners/admins of you/my-app  (configured, so on by default)
notices ready: posting ask, alert, reminder to C0123ABCD
web UI  http://127.0.0.1:8765/   (localhost only)
runner  started. Ctrl-C to stop. It never approves anything: it stops at every gate and waits for you.
```

If any check says `FAIL`, the UI still comes up so you can read the failures, but the runner does not
start.

Drop `--live` and it runs the same way against the fixture world. That's the safe way to learn the UI.

### One extra step if you point it at your own repository

A cleanup is judged by running **your** repository's tests before and after the model's edits. A
repository with no meaningful tests can't be judged, so `guardian cleanup` refuses it outright rather
than letting a model edit code nothing can check.

So before you point this at a repo, paste the prompt in
**[docs/TEST_READINESS_PROMPT.md](docs/TEST_READINESS_PROMPT.md)** into any coding agent (Claude Code,
Cursor, Copilot — whatever you use), pointed at that repo, and merge the test suite it writes. It's a
one-off per repository, not per cleanup. More copy-paste prompts are in [docs/PROMPTS.md](docs/PROMPTS.md).

---

## A ready-made target: `experiment_lab`

Don't have a repository with live experiments handy? This one ships with a small one, **LearnLoop** —
a Streamlit app vendored in as the **[`experiment_lab`](https://github.com/dtw-code/experiment_lab)**
submodule, pinned at a commit known to be clean. It exists for exactly one reason: to be something
Experiment Guardian can point at and cleanly run its whole lifecycle against, end to end, with nothing
to configure by hand.

```powershell
git submodule update --init --recursive
```

It carries five flags, each wired to a different experiment that is built to land on a different
verdict — a winner, a harmful variant, a systemic failure, a severe-harm mean metric, and an
inconclusive two-metric case. Each flag's code is a **self-contained block**: the flag's name never
appears outside its own block, so `guardian cleanup`'s locality check can delete a block (and the
import or constant that only it uses) without the edit reaching into a neighbour's code — the thing a
real cleanup pack has to get right. It already has a committed `cleanup.yaml` and a real test suite
that fails when the flag's own behaviour breaks, so it needs no trip through
[`TEST_READINESS_PROMPT.md`](docs/TEST_READINESS_PROMPT.md) first.

To generate the traffic that gives those experiments a verdict:

```powershell
cd experiment_lab
py -m learnloop.sim --users 3000
```

Results land in the warehouse a few minutes later; refresh them with `guardian refresh <id>` or in
the Flagsmith console. If the flags, metrics or experiments themselves ever need recreating — after a
reset, or to run the lab against your own Flagsmith project — see
**[experiment_lab/SETUP.md](experiment_lab/SETUP.md)** for the exact, idempotent recipe
(`spikes/seed_lab.py --apply --start`), and
**[docs/PROMPTS.md](docs/PROMPTS.md#4-create-the-flags-metrics-and-experiments-for-a-demo-app)** for
a copy-paste prompt that does the same for a target repository of your own.

---

## The web UI

This is where you actually live. `guardian run` serves it at **http://127.0.0.1:8765/** — no build
step, no npm, server-rendered HTML.

| Page | What's on it |
| --- | --- |
| **Home** | Open questions first. Runner status, errors, a big DRY RUN / LIVE banner, and a kill switch that stops every write immediately. |
| **Experiments** | Each experiment's verdict, whether its data is trusted, and if not, which gate failed and by how much. The raw metric numbers sit next to the plain-English summary. |
| **Proposals** | Where each proposal is in its lifecycle, what it's waiting for, and the pull request link once there is one. |
| **Trace** | Every audit event and every outbound API call, newest first, filterable. The audit chain is hash-linked, so tampering shows up. |

Each approval page shows you the evidence, the exact plan, and — for cleanups — the exact diff,
before you say yes. The things that *bind* a decision (the evidence hash and the plan hash) are not
form fields at all, so a stale or forged POST has nothing to say with.

### Getting access to the web UI

**On your own machine: nothing to do.** It binds to localhost only and records your answers as
`local-operator`. That is the right setup for one person on one laptop.

**If more than one person needs to approve** (or you want approvals to carry a real name), turn on
GitHub login. Then only **owners and admins of your configured GitHub repository** can get in, and
every approval is stamped with the GitHub login that gave it.

1. Go to **github.com → Settings → Developer settings → OAuth Apps → New OAuth App**.
2. Homepage URL: `http://127.0.0.1:8765`
3. **Authorization callback URL: `http://127.0.0.1:8765/auth/callback`** — this must match exactly, including the port.
4. Click **Generate a new client secret** and copy both the Client ID and the secret.
5. Hand them to the wizard:

```powershell
.venv\Scripts\python.exe -m guardian setup --only github-login
```

The wizard generates the cookie-signing secret for you (`GUARDIAN_SESSION_SECRET`) — you should never
type a 32-character "random" string yourself.

That's it: `guardian run` picks the login up on its own, no flag needed. Logging in narrows who may
approve and can never widen it, which is why it switches itself on. Two details worth knowing:

- Your GitHub token is used for exactly two reads (who are you, are you an admin of this repo) and then thrown away. It is never stored, logged, or put in the session cookie.
- Binding to anything other than localhost **without** login is refused outright. If you need a non-local bind, set the login up and pass a matching `--base-url` (and put the same URL in the OAuth callback).

`--no-auth` goes back to the local-operator UI. `--auth github` demands login and refuses to start
if it can't work — useful in a shared setting where silently falling back would be wrong.

---

## The keys you'll need

`guardian setup` asks for all of these, in this order, and validates each one. You never have to edit
`.env` by hand. Nothing here is needed for the fake world.

| Key | What it's for | Where you get it |
| --- | --- | --- |
| `FLAGSMITH_API_KEY` | Reading experiments, and every Flagsmith write | Flagsmith → **Organisation Settings → API Keys**. This is the admin (master) key, *not* an SDK key. |
| `FLAGSMITH_API_URL` | The Management API: ending an experiment, deleting a flag | `https://api.flagsmith.com` for Flagsmith Cloud, or your self-hosted URL. The wizard checks the routes it needs really exist. |
| `FLAGSMITH_CLIENT_ENV_KEY` | The identity probe that *verifies* a traffic shift actually took effect | Flagsmith → your environment's **SDK keys** (the client-side one). The wizard usually offers it to you automatically. |
| `FLAGSMITH_MCP_URL` | The read path | Already filled in: `https://mcp.flagsmith.com`. |
| `GITHUB_REPO` + `GITHUB_TOKEN` | Pushing a cleanup branch and opening the pull request | github.com → **Settings → Developer settings → Fine-grained tokens**. Limit it to **one repository**, with **Contents** and **Pull requests** set to read/write. Nothing else. |
| `TARGET_REPO_PATH` | The local clone the cleanup edits, in its own git worktree | A path on your disk, e.g. `C:/code/my-app`. Must be the repo's own git top level, with `origin` pointing at `GITHUB_REPO`. |
| `APPROVAL_HMAC_SECRET` | Signing approval tokens | **Generated for you.** Never typed, never asked for. |

Optional, and each one only switches on its own feature:

| Key | Turns on | Where you get it |
| --- | --- | --- |
| `OPENROUTER_API_KEY` + `LLM_MODEL_CODER` / `LLM_MODEL_NARRATOR` | Model-written cleanup diffs and English summaries. Without it, cleanup is report-only (it finds flag references and tells you, but proposes no edits) and messages come from templates. | [openrouter.ai](https://openrouter.ai) → Keys. Enabling code edits means source snippets from flag-touching files are sent to the model provider, which is why it needs `ALLOW_SOURCE_TO_LLM=1` on purpose. |
| `SLACK_BOT_TOKEN` + a channel ID | A Slack message when a gate opens | Slack → your app → **OAuth & Permissions** → bot token (`xoxb-…`), with `chat:write`. You also need the **channel ID** (`C0123ABCD`, from *View channel details*), not the name, and the bot must be `/invite`d to the channel. **Slack notices are one-way: nothing can ever be approved from Slack.** |
| `GITHUB_OAUTH_CLIENT_ID` + `GITHUB_OAUTH_CLIENT_SECRET` + `GUARDIAN_SESSION_SECRET` | Web UI login (see above) | GitHub OAuth app; the session secret is generated. |

Useful flags: `--only flagsmith|github|github-login|llm|metrics|slack|approval` re-runs one step,
`--check` lists which secrets are present (by name, never by value), `--rotate NAME` replaces one.
Full reference, including the environment variables the wizard doesn't ask about:
**[docs/CONFIGURATION.md](docs/CONFIGURATION.md)**.

Check what you've got at any time:

```powershell
.venv\Scripts\python.exe -m guardian doctor
```

---

## The rules that never bend

1. **No write without a human.** No Flagsmith write, no push, no pull request without an approval token bound to the exact plan and evidence a person saw. There is no merge call in this codebase and nothing deletes a flag by itself.
2. **Default is `dry_run`,** which has no write backend at all — not a disabled one, *none*. `--live` reaches the real API, and even then only the one Development environment you configured. Production is refused by the gateway if *any* step of a plan so much as names it, by id and by name.
3. **Verdicts come from code, not a model.** The model words messages and proposes edits; plain code accepts or refuses them.
4. **Anything unverified is marked `UNVERIFIED`** and takes the no-action branch. The system would rather do nothing than guess.
5. **No secret in graph state, the database, logs, prompts, commits or pull request text.** There's a test that fails if one shows up.
6. **Order matters:** shift the traffic, clean the code, you merge and deploy, *then* delete the flag. Last and separately.

## How well is it tested?

Honestly: this is the part the project is proudest of.

| Gate | What it covers | Result |
| --- | --- | --- |
| Fast gate | Unit + fixture tests: pure logic, plus whole decision graphs driven over recorded data. No credentials, no network. | **896 passed / 1 skipped**, ~4½ min |
| Scenario lock | 14 end-to-end scenarios through the real graphs | **14/14, 60/60 checks**, ~2 min |
| Slow tier | 134 tests that spawn real processes and build real git worktrees, including `kill -9` mid-write | **134 passed**, ~10 min |
| Chaos | Random faults injected into the two paths that change things, then 8 + 7 invariants checked on whatever wreckage is left | **apply 30/30, finish 7/7** invariant-clean |

```powershell
.venv\Scripts\python.exe -m pytest -q -m "unit or fixtures"
```

The chaos runs are the interesting ones: lost responses *after* a call took effect, calls that answer
OK and do nothing, the process dying either side of a write, a probe that lies. The invariants that
must survive all of it include *no write without an earlier approval*, *no write took effect twice*,
*the flag is never deleted while the pull request is unmerged*, and *the audit chain still verifies
with no secret in any database file*. The same seed replays the same faults.

Those invariants aren't decoration — the first full chaos run on the finish path found a real bug on
its first pass. Details and all the commands: **[docs/TESTING.md](docs/TESTING.md)**.

## Known limits

Stated plainly, because a limit nobody wrote down is a limit somebody will meet.

- **Slack can tell you a gate is open; it can never answer one.** There's no inbound route at all, so "nothing is auto-approved" holds by construction rather than by a check.
- **The web UI's GitHub login has never met github.com.** The OAuth flow is tested against a fake GitHub API only. The first real login is, as far as this repo knows, untested.
- **The concurrency fix itself hasn't had a live run yet.** One pull request per repository at a time, and rebuilding a cleanup when its base moves, are covered by the suites against a real git repository and a fake GitHub. They have not yet been through a live `guardian run` on a second concurrent cleanup.
- **A cleanup gets one attempt at a diff.** If its edit is correct but breaks a neighbouring test, the run fails rather than trying again — which is what happened to one of the live cleanups above.
- **A cleanup can turn passing tests into *skipped* ones and still read green.** The comparison looks for new failures and for "no tests at all", so coverage loss is invisible to it. It is stated in the pull request body and it blocks nothing — the call is yours.
- **Only a Python cleanup pack exists.** Other languages aren't built.
- **One project, one environment.** Everything is scoped to the single Development environment you configure.
- **Some `policy.yaml` numbers ship demo-calibrated** (a 0.60 metric ceiling, `min_runtime_hours: 0`). They're commented as such. Put real numbers in before real traffic.
- **The flags the live runs used are gone** — they were deleted, which was the point. Reproducing an end-to-end run needs a fresh experiment created in the Flagsmith UI; [docs/RUNBOOK.md](docs/RUNBOOK.md) says how. The agent never creates experiments.

---

## Where everything is

| | |
| --- | --- |
| **[docs/RUNBOOK.md](docs/RUNBOOK.md)** | Step by step, twice: the fake world, then the live path with every irreversible step marked, plus a table of what each error message means. |
| **[docs/CONFIGURATION.md](docs/CONFIGURATION.md)** | Every key and setting, what breaks without it, and how `policy.yaml` works. |
| **[docs/TESTING.md](docs/TESTING.md)** | The four gates, the 14 scenarios, and the chaos invariants. |
| **[docs/PROMPTS.md](docs/PROMPTS.md)** | Copy-paste prompts to make this easier: getting a repo cleanup-ready, filling in `policy.yaml`, debugging a run. |
| **[docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)** | How it's built and where to change it: layers, the single gateway all writes pass through, the decision ladder, durability, known gaps. |
| **[docs/dev/](docs/dev/)** | The build history — design decisions and their reasons, what the live API calls really returned, and the per-milestone reports. Read this before re-litigating a decision. |
| **[experiment_lab/](experiment_lab/)** | A submodule: a small, pre-wired demo app to point this at, covering all five verdicts. [SETUP.md](experiment_lab/SETUP.md) has the recipe to (re)create its flags, metrics and experiments. |

Python 3.13, LangGraph, SQLite, Starlette. ~13,800 lines in `guardian/`, ~800 tests. The policy lives
in `policy.yaml`, which is strict: an unknown key is an error, not a warning.

## License

MIT — see [LICENSE](LICENSE).
