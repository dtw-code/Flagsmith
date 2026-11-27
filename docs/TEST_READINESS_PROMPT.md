# Repository readiness: the prompt to hand a coding agent

Experiment Guardian lets a model edit your code to remove a dead feature flag, and then decides
whether that edit was safe by **running your own tests before and after it**. If your repository has
no tests, that check has nothing to measure and the safety net is theatre. `guardian cleanup`
therefore refuses outright on a repository that is not ready (see §3 below).

If it refuses, the fix is to add tests first. Below is a prompt you can paste into any coding agent
— Claude Code, Cursor, Copilot, Codex, whatever you use — pointed at the repository that needs them.
It is deliberately generic: no mention of flags, Guardian, or this project.

---

## 1. The prompt

> You are adding an automated test suite to this repository. It currently has little or no test
> coverage, and the goal is a suite that would **fail loudly if someone changed this code's
> behaviour by mistake**. That is the only thing I care about. I do not want a high coverage
> percentage achieved with tests that cannot fail.
>
> **First, before writing anything, survey and report back:**
>
> 1. The language, version, package manager and build system.
> 2. Whether a test framework and a test runner already exist. If one does, use it; do not
>    introduce a second.
> 3. The entry points: what actually runs — CLI commands, HTTP handlers, exported functions, a UI,
>    scheduled jobs.
> 4. The **behaviour this code is responsible for**, in your own words, as a short list. Not a list
>    of files — a list of things that are supposed to happen.
> 5. Anything that makes testing hard right now: network calls at import time, global state, a
>    database or third-party SDK constructed at module level, hard-coded credentials, no dependency
>    injection, functions that both compute and print.
> 6. Any existing CI configuration, and whether it currently runs tests.
>
> Show me that survey and your proposed plan, including which behaviours you will cover first, and
> **wait for my approval before writing code**.
>
> **Then, once I approve, write the tests to these rules:**
>
> - **Test behaviour, not implementation.** Assert on what a function returns or what a request
>   answers, not on which internal helper it called. A test that breaks when I rename a private
>   method is a liability.
> - **Every test must be able to fail.** After writing each one, verify this: deliberately break the
>   code it covers, confirm the test fails, then restore the code and confirm it passes. Tell me
>   about any test you could not make fail this way, and delete it or fix it.
> - **No test may depend on the network, the clock, the filesystem outside a temp directory,
>   or real credentials.** Inject or fake those boundaries. If a module makes network calls at
>   import time, say so — that is a code change I need to approve, not something to work around with
>   a mock of the whole module.
> - **Cover the unhappy paths.** Empty input, missing keys, wrong types, boundary values, a
>   dependency that fails or times out. Error handling is where untested code actually hurts.
> - **Each test asserts one behaviour** and its name says what that behaviour is. Prefer
>   `test_rejects_an_order_with_no_items` over `test_order_2`.
> - **Never weaken a test to make it pass.** If the code looks wrong, stop and tell me; do not
>   adjust the assertion to match the bug.
> - **Deterministic.** No `sleep`, no randomness without a fixed seed, no dependence on test
>   execution order, no shared mutable state between tests. Run the suite three times and confirm
>   the same result.
> - **Avoid skips, and never write a test that skips itself.** A skipped test reads as a passing
>   test in most reports. In particular: do **not** write helpers or fixtures that skip when the
>   thing under test is missing — no `if not hasattr(mod, "f"): skip()`, no
>   `pytest.importorskip` on this repository's own modules, no `try: import x except: skip`. A test
>   whose subject has disappeared must **fail**, because its disappearance is the news. If something
>   genuinely cannot be tested yet, do not write a skipping placeholder — list it in your summary
>   instead.
>
> **Also do these, because they are what make the suite usable:**
>
> - Make the whole suite runnable by **one command**, exactly as it would run on a clean checkout,
>   and tell me that command. It must exit non-zero when a test fails.
> - Keep the whole suite fast — aim for under a minute. Put anything genuinely slow behind a
>   separate marker or tag and tell me how to run it.
> - Add a `pytest.ini` / `package.json` script / equivalent so the command needs no arguments.
> - Make sure the suite passes on a clean checkout with only the documented install step. Pin any
>   new test dependency.
>
> **Finally, report back with:**
>
> - The one command to run the suite, and the counts it produces: how many tests pass, fail and
>   skip.
> - **A table of the behaviours from your survey against the tests that now cover each**, and
>   plainly, which behaviours are still uncovered.
> - Which tests you verified can fail, by breaking the code, and any you could not.
> - Any bug you found in the code while writing tests. Do not fix it unless I ask — tell me.
> - Any change to production code you had to make for testability, and why.

---

## 2. Two things worth adding to that prompt for this workflow

If the repository is going to be a Guardian cleanup target, add these two lines:

> - This repository has feature flags in it. For each flag, make sure **both** sides of the branch
>   are covered: the behaviour when the flag is on and the behaviour when it is off. Name those
>   tests after the behaviour, not after the flag.
> - Conversion or analytics tracking calls must have a test that asserts they happen. They must
>   survive a flag being removed, and a test is how that gets noticed.

Why: a cleanup removes the losing branch and keeps the winning one. If only the winning path was
tested, the removal looks free. If only the losing path was tested, the test dies with the branch
and takes your signal with it — which is exactly the situation `D-I9-16` describes.

---

## 3. Two prerequisites, not one

The prompt gives you the suite. A target repository also needs a **`cleanup.yaml` at its root with a
`test:` command**, because that is how the system learns how to run your tests. `guardian setup`
step 7 writes one for you — into the repository, in the schema the loader accepts, and it never
overwrites an existing file (`D-I12-07`). Check it afterwards: `commands.test` must be the command
that really runs your suite from a clean checkout.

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
