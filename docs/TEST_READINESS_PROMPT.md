# Repository readiness: the prompt to hand a coding agent

Experiment Guardian lets a model edit your code to remove a dead feature flag, and then decides
whether that edit was safe by **running your own tests before and after it**. If your repository has
no tests, that check has nothing to measure and the safety net is theatre. `guardian cleanup`
therefore refuses outright on a repository that is not ready (see §3 below).

If it refuses, the fix is better tests. Below is a prompt you can paste into any coding agent
— Claude Code, Cursor, Copilot, Codex, whatever you use — pointed at the repository (with or without existing tests).
It names no product and works on any repository; the flag rules are there because a cleanup is judged by them.

---

## 1. The prompt

> Make this repository's automated tests good enough to **fail loudly if someone changed its behaviour
> by mistake**. Coverage percentage does not matter; a test that cannot fail is worse than none.
>
> **1. Survey, then wait for my approval.** Keep it under about 40 lines and do not paste files.
> Report: language and test runner (reuse any existing one, never add a second); entry points (page,
> handler, CLI); the behaviours this code is responsible for, as a short list; every feature flag key
> the code reads and the values or branches it acts on; anything that makes testing hard (network or
> SDK calls at import time, global state). **If tests already exist, run them and judge them: keep
> every one that passes and checks real behaviour, and list any that are tautological, skip
> themselves or are broken.** Then propose only the gaps to fill.
>
> **2. After approval, add or fix tests to these rules:**
> - Test behaviour, not implementation. One behaviour per test, named after it.
> - Cover unhappy paths: empty, missing or wrong-type input, boundaries, a failing dependency.
> - Give every flag value or branch a test through the real entry point (page, handler, CLI), with the
>   flag faked where the SDK is read. If the entry point runs at import or script level (Streamlit,
>   for example), use the framework's test harness. Tracking calls (`track`, `track_event`) get a test
>   that they fire once.
> - No network, clock, real credentials or files outside a temp dir; fake those boundaries.
>   Deterministic: no sleeps, fixed seeds. Ask before changing production code for testability.
> - Never skip, self-skip or weaken a test to make it pass. If the code looks wrong, tell me.
> - Prove tests can fail: for every flag-branch test and one test per file, break the code slightly,
>   see the test fail, then restore it with `git checkout -- <file>`.
> - Work on a new branch from a clean tree. While iterating run only the new tests; run the whole
>   suite at the end. Put timeouts on commands, and stop and report after three failed attempts at
>   one problem.
> - One command runs the suite (`pytest.ini` or equivalent), exits non-zero on failure, takes under a
>   minute and passes on a clean checkout.
>
> **3. Make the repository readable by the cleanup tool.** Create `cleanup.yaml` at the repository
> root (if one exists, fix it rather than replace it) with exactly these keys, and no others:
> - `sdk_calls`: every function the code reads flags through, **including your own wrappers**
>   (for example `[flag, experiment, get_feature_value]`), found from the survey.
> - `keep_patterns`: the tracking call prefixes that must never be edited, e.g. `["track(", "track_event("]`.
> - `exclude`: files to leave alone, e.g. `["flagsmith.json", "**/*.lock"]`.
> - `commands.test`: the one suite command, with `{python}` standing in for the interpreter, e.g.
>   `"{python} -m pytest -q -p no:cacheprovider"`. Optionally `commands.lint` the same way.
>
> Then commit everything (tests, `cleanup.yaml`, config) on your branch, because the tool runs from a
> fresh checkout and cannot see untracked files.
>
> **Report:** that command and the pass/fail/skip counts; a table of behaviours and flag branches
> against the tests covering them, naming what is uncovered; which existing tests you kept and which
> you changed; the `cleanup.yaml` you wrote; any bug you found (do not fix it); any production change you made.

---

## 2. Why the prompt asks about flags and tracking

These rules used to be an optional add-on, and a trial run on a small Streamlit app showed the cost: the
agent produced 40 passing tests, all for helper functions, and none exercised the flag-gated branches in
the page code, so removing a losing arm could not have failed any test. They are now part of the prompt
(the survey of flag keys, the flag and tracking rules, and the per-branch rows in the report).

Why: a cleanup removes the losing branch and keeps the winning one. If only the winning path was
tested, the removal looks free. If only the losing path was tested, the test dies with the branch
and takes your signal with it — which is exactly the situation `D-I9-16` describes.

---

## 3. Two prerequisites, not one

The prompt gives you the suite. A target repository also needs a **`cleanup.yaml` at its root with a
`test:` command**, because that is how the system learns how to run your tests. `guardian setup`
step 7 writes one for you if the agent did not — into the repository, in the schema the loader accepts, and it never
overwrites an existing file (`D-I12-07`). Check it afterwards: `commands.test` must be the command
that really runs your suite from a clean checkout. Also check `sdk_calls`: it must list the functions your
code actually reads flags through (setup guesses `get_feature_value` and `is_feature_enabled`). If it does
not, the guard that stops a cleanup touching other flags silently finds nothing.

Without it, readiness refuses with `no_test_command` even though the tests exist.

## 4. What the readiness check actually enforces

Readiness is checked in `cleanup_graph.baseline`, in a fresh git worktree, **before the model is
shown anything**. It refuses — and the job ends `CLEANUP_FAILED`, with nothing edited — when:

| Refusal | Condition |
| --- | --- |
| `worktree_missing` | The working copy is gone. A missing directory must never read as "all green" (`D-I9-14`) |
| `no_commands` | `cleanup.yaml` configures no lint, build or test command at all |
| `no_test_command` | `cleanup.yaml` configures **no `test` command**. Lint and build cannot tell whether behaviour changed (`D-I12-05`) |
| `no_tests` | The test command ran and **collected nothing**. A cleanup verified against an empty suite is not verified (`D-I12-05`) |

If the baseline runs and tests fail, that is *not* a refusal: the failures are recorded, and
`cleanup.compare` afterwards only objects to failures that are **new**. A repository with
pre-existing red tests can still be cleaned safely; a repository with no tests cannot.

After the edits, the same commands run again and `compare` refuses the diff when lint or build
regressed, when a test that passed now fails, when the runner did not complete, or when no tests ran
at all.

**The one gap, stated plainly:** `compare` does not block on a *drop* in passing tests. 12 passing
becoming 2 passing and 8 skipped is reported but not refused (`D-I9-16`). It is in the pull request
body in bold (§5) and in the A3 approval text, so a person sees it — the decision to make it
blocking is yours and has not been taken.

### What readiness does not check — read this before trusting it
The gate is a floor, not a guarantee. It proves tests **exist and run**. It cannot prove they are
any good, and a repository with one trivial test passes it.

Specifically, nothing in the gate detects:

- **Tests that cannot fail.** A tautological test satisfies every check here.
- **Tests that do not touch the code a cleanup will edit.** `compare` can only report a failure a
  test actually produces. If no test exercises the flag's branches, removing one of them is
  invisible to the suite and the diff reads green.
- **A suite that skips itself.** This is the one that bit us: the target repo's test helper skipped
  when the function under test was gone, so a correct removal turned 12 passing tests into 2
  passing and 8 skipped and nothing failed (`D-I9-16`). That is why §1 now forbids self-skipping
  tests outright.

So the honest division of labour: **the gate catches "no tests"; the prompt is what gets you tests
worth having; and the before/after counts in the pull request (§5) are the backstop for when the
first two were not enough.** Read those counts.

A closable gap, not yet built: the system already knows which files reference the flag, so it could
also refuse when **no test file references the flag being removed** — a cheap, deterministic signal
that this particular cleanup is unverifiable even though the suite as a whole is healthy. That check
does not exist today.

---

## 5. What the pull request tells a code owner

The body of every cleanup PR carries a table built from the **test runner's own output**, parsed in
`cleanup.run_checks` — not a model's summary of it. The model never sees these numbers and cannot
influence them:

```
## Verification

This repository's own commands, run in a worktree before the edits and again after them. The
counts are parsed from the test runner's output, not summarised by a model:

| | before | after |
| --- | --- | --- |
| passed | 6 | 4 (-2) |
| failed | 0 | 0 |
| skipped | 0 | 0 |
| tests that ran | 6 | 4 (-2) |
| lint | pass | pass |
| build | pass | pass |

**2 fewer tests pass than before this change** (6 to 4). No test that passed before now fails, so
this is lost coverage rather than a regression - usually a test for the removed branch that can no
longer assert anything. Confirm that is what happened before merging.
```

The warning paragraph appears only when the passing count fell. The same sentence is shown at the
A3 approval, before anything is pushed, so the drop is visible at the gate as well as in the PR.

Both numbers come from the same worktree: the baseline runs on the commit the branch is cut from,
the "after" run on the committed edits. Nothing else runs in between, so the comparison is
apples to apples.
