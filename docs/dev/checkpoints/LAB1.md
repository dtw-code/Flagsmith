# LAB1 — five live experiments, one per verdict

**2026-11-28.** Project **56888 / Development 121707** was empty (the earlier `lesson_loading`
experiment 1542 and metrics 1611–1613 had been deleted). It now carries five running experiments, one
for each rung of the guardian's ladder, driven by the real app at
`Flagsmith_dummy_app/experiment_lab`.

## Built

* `spikes/seed_lab.py` — idempotent provisioner: 5 multivariate flags, 6 metrics, 5 experiments with
  metrics attached inline, then `POST .../start/`. `--apply` / `--start`, id map to `out/lab_ids.json`.
* `spikes/record_lab.py` — records the three read payloads per experiment into `fixtures/real/`.
* `policy.yaml` — metrics 1767–1772 declared; `primary_metric_map` entries for 1724–1727 and
  **deliberately none for 1728**.
* `tests/fixtures/test_lab_verdicts.py` (20 tests) — all five verdicts replayed from the recorded live
  payloads under the shipped policy.
* `tests/unit/test_policy_live.py` — six new tests pinning the lab's policy decisions, including that
  1728 stays out of `primary_metric_map`.
* The app itself was rewritten around these five: `learnloop/experiments.py` (new, one block per flag),
  retuned `knobs.py`, a threaded `sim.py`, `cleanup.yaml` pointed at this app's real call names, and
  one test file per experiment flag. `EXPERIMENTS.md` is the observation guide.

## Verdicts reached live, first read

~3,060 learners, then `guardian refresh`, then `guardian verdicts --live --detail`:

| exp | flag | metric | control → variant | verdict | next node |
| --- | --- | --- | --- | --- | --- |
| 1724 | `pricing_layout` | 1767 occurrence | 0.1936 → 0.3321, lift +0.715, ci [+0.483,+0.948], win 1.000 | **WINNER** | create_rollout_proposal |
| 1725 | `quiz_timer` | 1768 occurrence | 0.5027 → 0.4318, lift −0.141, ci [−0.211,−0.070], win 0.000 | **HARMFUL_VARIANT** | create_rollback_proposal |
| 1726 | `help_widget` | 1769 occurrence | 0.2279 → 0.2137, wilson_ctrl 0.2060 vs ceiling 0.050 | **SYSTEMIC_FAILURE** | notify_only, HIGH, alert |
| 1727 | `lesson_loading` | 1770 **mean** | 1501.5 → 2384.0 ms, lift +0.588, ci [+0.558,+0.618], win 0.000 | **SEVERE_HARM** | create_rollback_proposal, HIGH |
| 1728 | `streak_reminder` | 1771 + 1772 occurrence | 0.2975→0.3077 (win 0.727), 0.4043→0.4022 (win 0.453) | **INCONCLUSIVE** | record_no_decision |

No experiment needed a second traffic run or a threshold change. Every number came from the shipped
`policy.yaml`; only the traffic was calibrated.

## Three facts worth not re-learning

* **`create_feature` silently drops `multivariate_options[].key`** (still true, B1 found it). A null
  key means the SDK sends **no exposure at all**, because `get_experiment_flag` requires
  `flag.variant` — the experiment would collect nothing and look like a traffic problem.
  `update_feature_multivariate_option` does accept `key`, so `seed_lab.py` sets it in a second pass.
* **The MCP `create_metric` tool does not declare `definition`**, so the server strips it and the API
  answers `400 {'definition': ['This field is required.']}`. Metrics go through
  `POST /api/v1/environments/{env_key}/experiment-metrics/` instead.
* **`create_experiment` attaches inline `metrics` but does not echo them** — the response shows
  `metrics: []` while `get_experiment` shows them attached, and re-posting answers
  `400 "Metric is already attached"`. Read the experiment back rather than trusting the create response.

## Not done

* The five proposals the verdicts route to were **not created or approved**. Nothing has been written
  to any flag; the only writes made were the creations above plus `start/` and the two recompute
  routes, none of which changes what is served.
* The six plain flags (`maintenance_mode`, `legacy_leaderboard`, …) exist only in the app's defaults,
  not in project 56888. The app runs fine on the defaults; `guardian cleanup`'s stale-flag path has
  nothing live to point at until they are created.
* `min_sum_mean` is still 0, so the mean-family volume floor remains off for metric 1770 as it was for
  1613.
* The old `primary_metric_map` and `metrics` entries for project 55611 are still in `policy.yaml`:
  the recorded-payload tests from I4/I5 and `D-N-08` depend on them, and those experiments no longer
  exist to be confused with.
