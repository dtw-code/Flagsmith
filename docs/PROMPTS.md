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
