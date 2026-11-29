# Copy-paste prompts

Three jobs here are genuinely easier with a coding agent (Claude Code, Cursor, Copilot, Codex —
whichever you use). These are the prompts. Nothing here talks to Experiment Guardian; you paste them
into your agent and then bring the result back.

---

## 1. Get your repository ready for a cleanup

**When:** before the first time you point Experiment Guardian at one of your own repositories. Once
per repository, not once per cleanup.

**Why:** a cleanup is accepted or refused by running *your* tests before and after the model's edits.
A repository with no meaningful tests can't be judged, so `guardian cleanup` refuses it with
`no_test_command` or `no_tests` rather than letting a model edit code nothing can check.

The prompt is long and lives in its own file, because it also explains what "ready" does and does not
prove: **[TEST_READINESS_PROMPT.md](TEST_READINESS_PROMPT.md)**. Paste section 1 of that file into
your agent, pointed at the repository, and merge what it produces.

---

## 2. Fill in `policy.yaml` for your own experiments

**When:** after `guardian setup`, before you trust a verdict.

**Why:** `policy.yaml` decides everything, and it refuses to guess. Nothing is inferred from a
metric's name — a person declares which metric decides each experiment and which metrics are
critical. `guardian setup --only metrics` drafts the two blocks into `policy.draft.yaml`; this prompt
helps you decide what to move across.

First run:

```powershell
.venv\Scripts\python.exe -m guardian setup --only metrics
```

```powershell
.venv\Scripts\python.exe -m guardian verdicts --live --detail > verdicts.txt
```

Then paste this, with `policy.yaml`, `policy.draft.yaml` and `verdicts.txt` in context:

> I have a feature-flag experimentation policy file, `policy.yaml`, a machine-written draft of
> per-metric settings in `policy.draft.yaml`, and the current per-metric decision output in
> `verdicts.txt`. Help me move the draft into the real file **deliberately**, not wholesale.
>
> 1. For each experiment in the draft, tell me which metric it proposes as primary and why that is
>    or isn't the metric I'd want deciding a rollout. Flag any experiment with more than one
>    plausible primary metric — I need to choose those myself.
> 2. For each metric, recommend `criticality` (`critical` means a harmful result raises an alert
>    rather than a quiet proposal) and say what business consequence justifies that. Don't guess
>    from the metric's name; ask me where you can't tell.
> 3. For each proposed `abs_ceiling`, check it against the **control arm's** rate in `verdicts.txt`.
>    A ceiling the control arm already breaches makes every verdict `SYSTEMIC_FAILURE`, which
>    produces no proposal at all. Tell me which proposed ceilings have that problem.
> 4. List any value in `policy.yaml` that is commented as a demo setting and tell me what the real
>    value should be for production traffic.
>
> Output the exact `metrics:` and `primary_metric_map:` blocks to paste in, with a one-line comment
> on each entry saying who decided it and on what grounds. The loader is strict and rejects unknown
> keys, so use only the vocabulary already present in `policy.yaml`.

---

## 3. Work out why nothing is happening

**When:** the runner is up, the UI loads, and no proposal ever appears. This is almost always a
data-integrity gate doing its job, not a bug.

Gather the three things that actually answer it:

```powershell
.venv\Scripts\python.exe -m guardian doctor
```

```powershell
.venv\Scripts\python.exe -m guardian verdicts --live --detail
```

```powershell
.venv\Scripts\python.exe -m guardian refresh
```

Then paste this with that output and your `policy.yaml`:

> This tool reads A/B experiment results and only proposes a rollout or rollback when the data passes
> a set of integrity gates. Nothing is being proposed. Here are `guardian doctor`, the detailed
> verdict table, and my `policy.yaml`.
>
> For each experiment, tell me in one line which gate it failed and by how much — the sample-size
> floors, the results-age limit, the sample-ratio check, the runtime floor, or simply not enough
> evidence to call a winner. Then tell me which of those are **real** (the experiment genuinely needs
> more traffic or more time) and which are a **configuration** problem on my side (a stale results
> timestamp needing a refresh, a missing `primary_metric_map` entry, a ceiling the control arm
> breaches, an environment not in `allowed_environments`). Don't suggest loosening a threshold to make
> something pass unless you can say why the loosened value is still defensible.

The usual answers, in order of likelihood: results are stale and need `guardian refresh`; the
experiment has no `primary_metric_map` entry so it can never reach a winner; the experiment has no
traffic; or `allowed_environments` doesn't name your environment yet, in which case every write would
be refused anyway.

[RUNBOOK.md](RUNBOOK.md) has a table of what each specific failure message means.

---

## 4. Create the flags, metrics and experiments for a demo app

**When:** you want a target repository you can point Experiment Guardian at end to end, but it has no
live experiments yet — only code you'd like to wire some flags into. This is Path B0/B1 of
[RUNBOOK.md](RUNBOOK.md): **the agent never creates experiments**, that part is yours, but a coding
agent can do the surrounding work (the flags, the code paths, the metrics, the tests) from a plan you
approve, leaving only the handful of Flagsmith-console clicks to you.

**The worked example**: [`experiment_lab`](../experiment_lab/), the demo app vendored into this repo
as a submodule, was built exactly this way. Its **[SETUP.md](../experiment_lab/SETUP.md)** is the
record of precisely what got created (flag ids, metric ids, event names, experiment configuration)
and the two real API quirks that cost time to find — a multivariate option's `key` silently stored as
`null` by one tool and not the other, and metric creation needing a raw Management API call because
the MCP tool drops `definition`. Read it before you start; it will save you from re-discovering both.
Its **[EXPERIMENTS.md](../experiment_lab/EXPERIMENTS.md)** shows the design rule that makes a cleanup
tractable at all: one self-contained code block per flag, so a `guardian cleanup` can delete a block
without its edit reaching past that flag's own `window_lines` in `cleanup.yaml`.

Paste this, with your repository open and `policy.yaml`'s verdict ladder in context (or point it at
`experiment_lab/SETUP.md` as the example to follow):

> I want to wire a new A/B experiment into this codebase so Experiment Guardian can run its full
> lifecycle against it. Help me:
>
> 1. Pick (or add) a feature flag, and show me exactly where to read it and where to send its
>    conversion event — one self-contained block of code, the flag's name appearing nowhere else in
>    the file, so a future cleanup's edit can't reach past it (`window_lines` in `cleanup.yaml`).
> 2. Write (or extend) a `cleanup.yaml` test command and the test(s) that actually exercise this
>    flag's two arms, so a cleanup has something real to verify against.
> 3. Tell me, in order, the console steps I still need to do myself: the multivariate flag (control +
>    variant, and the variant's `key` — don't let it default to null), the metric (occurrence or
>    mean, and which direction is "better"), and the experiment (which metric, `expected_direction`,
>    rollout and split). Don't do these for me — just make the list precise enough that I can't get
>    a step wrong.
> 4. Suggest the `primary_metric_map` entry this experiment needs in `policy.yaml`, and the
>    `abs_ceiling` question I should ask myself if this metric is a failure rate.
> 5. Tell me how to generate traffic against it headlessly (no browser), so I can get a verdict
>    without waiting on real users.
>
> Match the self-contained-block structure already in this codebase if there is one — don't introduce
> a different convention.

Once the experiment is running and has traffic, `guardian verdicts --live --detail` tells you whether
it has a trustworthy result yet; if not, prompt 3 above says why.
