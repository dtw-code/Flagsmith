"""`policy.yaml` against the live project: the thresholds approved at I5.

These are not tests of the ladder — `test_stats.py` does that. They pin the *policy*, because every
threshold here was approved by a person on the strength of specific live numbers, and the numbers
are not re-derivable from the code. If one of these fails, somebody changed a number a person
signed off; the fix is to ask them again, not to update the expectation.

The one that matters most is `test_the_381_ceiling_sits_in_the_window_that_keeps_the_harm_visible`.
"""
from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path

import pytest

from guardian import stats
from guardian.policy import load
from guardian.stats import wilson_lower

ROOT = Path(__file__).resolve().parent.parent.parent
REAL = ROOT / "fixtures" / "real"

# Every experiment seen live in project 55611 / Development at I5, with the metric it declares.
# A new experiment in the project must be added here AND to policy.yaml, which is the point.
LIVE_EXPERIMENTS = {
    "661": "381",     # Guardian Payment Failure Test -> Payment Failure Rate (decrease)
    "657": "643",     # Parity Check A/A Test         -> parity_payment_success (increase)
    "654": "380",     # payment_broski                -> Payment Success Rate (increase)
    "496": "480",     # Instant REFUND               -> Refunds Requested (decrease)
    "495": "380",     # CHECKOUT CONFIG              -> Payment Success Rate
    "494": "380",     # PROMO BANNER                 -> Payment Success Rate
    "410": "363",     # Payment Button A/B Test      -> payment_completed_metric (increase)
    "438": "380",     # payment_broski (earlier id)  -> Payment Success Rate
}

# The LearnLoop experiment lab, project 56888 / Development 121707, created 2026-11-28. Five running
# experiments, one per rung of the ladder, each with the metric it declares in Flagsmith. The verdicts
# they actually reached live are recorded in `checkpoints/LAB1.md`.
LAB_EXPERIMENTS = {
    "1724": "1767",   # E1 pricing layout  -> subscription_started  (WINNER)
    "1725": "1768",   # E2 quiz timer      -> quiz_passed           (HARMFUL_VARIANT)
    "1726": "1769",   # E3 help widget     -> support_ticket_opened (SYSTEMIC_FAILURE)
    "1727": "1770",   # E4 lesson loading  -> lesson_load_ms, MEAN  (SEVERE_HARM)
}
# E5 has TWO goal metrics and no primary named, on purpose: see the test at the bottom of this file.
LAB_NO_PRIMARY = "1728"
LAB_GOAL_METRICS = ("1771", "1772")   # daily_return, streak_continued


@pytest.fixture(scope="module")
def policy():
    return load(ROOT / "policy.yaml")


# --------------------------------------------------------------- the map that gates WINNER
def test_every_live_experiment_has_a_primary_metric(policy):
    """Without an entry the ladder reports `no_primary_metric` and can never reach WINNER.

    This is the failure mode that is easy to miss: the experiment still gets a verdict, so nothing
    looks broken, but no winner can ever be promoted from it.
    """
    missing = {e for e in LIVE_EXPERIMENTS if e not in policy.primary_metric_map}
    assert not missing, f"no primary metric configured for live experiment(s) {sorted(missing)}"


def test_the_primary_metric_matches_the_metric_the_experiment_declares(policy):
    for exp, metric in LIVE_EXPERIMENTS.items():
        assert policy.primary_metric_map[exp] == metric, \
            f"experiment {exp} declares metric {metric} in Flagsmith"


def test_every_referenced_metric_has_a_policy_entry(policy):
    """A metric with no entry falls back to defaults, which silently disables its ceiling."""
    missing = {m for m in LIVE_EXPERIMENTS.values() if m not in policy.metrics}
    assert not missing, f"no metrics entry for live metric(s) {sorted(missing)}"


def test_the_dummy_fixture_entries_are_still_present(policy):
    """The scenario suite depends on them, so the live additions must not have replaced them."""
    for mid in ("9104", "9105", "9106", "9107", "9108"):
        assert mid in policy.metrics
    assert "9001" in policy.primary_metric_map


# --------------------------------------------------------------- the approved thresholds
def test_the_approved_thresholds_are_unchanged(policy):
    assert policy.severe_min_relative_worsening == 0.25, "approved at I5"
    assert policy.max_results_age_minutes == 30, \
        "approved at I5: refresh an experiment with `guardian sim --send`, do not raise this"
    assert policy.win_probability_semantics == "good_direction", "settled at I4"
    assert tuple(policy.allowed_environments) == (121707,), (
        "project 56888 Development only; Production (121708) is never listed. This moved from the "
        "previous account's 119158 when setup was re-run; it is merged from policy.draft.yaml by a "
        "person, and `preflight.environments_check` refuses to start quiet if the two disagree")


def test_381_is_the_only_critical_live_metric(policy):
    """Criticality drives priority and `alert`. Approved at I5: payment failure only."""
    critical = {m for m in LIVE_EXPERIMENTS.values()
                if policy.metrics[m].criticality == "critical"}
    assert critical == {"381"}


# --------------------------------------------------------------- the ceiling decision
def test_the_381_ceiling_sits_in_the_window_that_keeps_the_harm_visible(policy):
    """The reason 0.60 was chosen, expressed as the constraint it has to satisfy.

    A ceiling is compared against the Wilson LOWER bound. Live demo traffic on experiment 661 puts
    control at 0.4326 and the bad variant at 0.8013. The ceiling must land strictly between them:

    * at or below control's bound, CONTROL breaches, the verdict becomes SYSTEMIC_FAILURE
      ("a rollback would not help") and routes to notify_only — the rollback proposal the whole
      system exists to produce never happens;
    * above the variant's bound the ceiling is inert, which is merely a missed opportunity.

    So this asserts the window, not just the literal 0.60: a future re-calibration against
    different traffic should still have to satisfy it, or explain itself.
    """
    ceiling = policy.metrics["381"].abs_ceiling
    control = wilson_lower(117, 236, policy.wilson_z)
    variant = wilson_lower(216, 254, policy.wilson_z)
    assert control == pytest.approx(0.4326, abs=1e-4)
    assert variant == pytest.approx(0.8013, abs=1e-4)
    assert control < ceiling <= variant, (
        f"ceiling {ceiling} must sit in ({control:.4f}, {variant:.4f}]: at or below the lower "
        "bound control itself breaches and the harm verdict is masked by SYSTEMIC_FAILURE")


def test_a_production_realistic_ceiling_would_mask_the_harm_on_demo_traffic(policy):
    """Demonstrates the trap rather than describing it, so the comment in policy.yaml is verifiable.

    This is the behaviour a person accepted when approving a demo-calibrated 0.60. It is deliberate
    and recorded in `D-I5-02`; the ladder is right and the traffic is the problem.
    """
    ev = json.loads((REAL / "i4_s3_evidence_661.json").read_text(encoding="utf-8"))
    assert stats.evaluate(ev, policy).verdict == "SEVERE_HARM"

    realistic = replace(policy, metrics={**policy.metrics,
                                         "381": replace(policy.metrics["381"], abs_ceiling=0.02)})
    masked = stats.evaluate(ev, realistic)
    assert masked.verdict == "SYSTEMIC_FAILURE"
    assert masked.next_node == "notify_only", "no rollback proposal would be created"


def test_480_has_no_ceiling_because_none_was_approved(policy):
    """Refunds are a guardrail and no live run has shown what a sane rate is here."""
    assert policy.metrics["480"].abs_ceiling is None
    assert policy.metrics["480"].kind == "standard", "`standard` leaves the ceiling path unused"


# --------------------------------------------------------------- end to end on recorded live data
@pytest.mark.parametrize("exp_id,expect,node", [
    (661, "SEVERE_HARM", "create_rollback_proposal"),
    (657, "INCONCLUSIVE", "record_no_decision"),
])
def test_the_live_payloads_reach_the_approved_verdicts(policy, exp_id, expect, node):
    ev = json.loads((REAL / f"i4_s3_evidence_{exp_id}.json").read_text(encoding="utf-8"))
    v = stats.evaluate(ev, policy)
    assert (v.verdict, v.next_node) == (expect, node)
    assert "no_primary_metric" not in v.codes(), "the I5 policy resolves a primary metric for both"


# --------------------------------------------------------------- the LearnLoop experiment lab
def test_every_lab_experiment_has_the_primary_metric_it_declares(policy):
    for exp, metric in LAB_EXPERIMENTS.items():
        assert policy.primary_metric_map.get(exp) == metric, \
            f"lab experiment {exp} declares metric {metric} in Flagsmith"


def test_every_lab_metric_has_a_policy_entry(policy):
    """Without an entry a metric is judged as standard with no ceiling - a default, not a decision."""
    declared = set(LAB_EXPERIMENTS.values()) | set(LAB_GOAL_METRICS)
    missing = {m for m in declared if m not in policy.metrics}
    assert not missing, f"no metrics entry for lab metric(s) {sorted(missing)}"


def test_the_support_ticket_ceiling_is_the_one_control_itself_breaches(policy):
    """E3 exists to produce SYSTEMIC_FAILURE, which only happens on a CONTROL-side breach.

    Live traffic on 1726 put control at 0.2279 with a Wilson lower bound of 0.2060 and the variant at
    0.2137 (bound 0.1922). A ceiling at or below the *control* bound is what makes the verdict
    SYSTEMIC_FAILURE rather than HARMFUL_VARIANT - the opposite of the window metric 381 has to sit in.
    """
    mp = policy.metrics["1769"]
    assert mp.kind == "failure_rate", "only a failure_rate metric activates abs_ceiling"
    assert mp.criticality == "critical", "E3 is meant to raise an alert and route to notify_only"
    control = wilson_lower(297, 1303, policy.wilson_z)
    assert control == pytest.approx(0.2060, abs=5e-3)
    assert mp.abs_ceiling < control, \
        f"ceiling {mp.abs_ceiling} must sit BELOW control's bound {control:.4f} for SYSTEMIC_FAILURE"


def test_the_lab_mean_metric_is_judged_and_carries_no_ceiling(policy):
    """1770 is the lab's only mean-family metric; a ceiling on it would mask the harm it demonstrates."""
    assert "mean" in policy.supported_aggregations, "E4 cannot be judged at all without this"
    assert policy.metrics["1770"].abs_ceiling is None
    assert policy.metrics["1770"].kind == "standard"


def test_the_inconclusive_experiment_has_no_primary_metric_on_purpose(policy):
    """E5 is the INCONCLUSIVE demonstration and an entry here would destroy it.

    1728 declares two goal metrics. With more than one the ladder refuses to choose for you: it
    reports `no_primary_metric` and can never reach WINNER, whatever the numbers do. Naming a primary
    would turn it into a winner candidate, so this asserts the absence rather than the presence.
    """
    assert LAB_NO_PRIMARY not in policy.primary_metric_map, (
        "experiment 1728 must stay out of primary_metric_map: it is the INCONCLUSIVE case, and the "
        "verdict depends on no primary being named")
    for metric in LAB_GOAL_METRICS:
        assert policy.metrics[metric].criticality == "standard"


def test_the_lab_adds_exactly_one_critical_metric(policy):
    """Criticality drives priority and `alert`. In the lab only the ceiling metric is critical."""
    lab = set(LAB_EXPERIMENTS.values()) | set(LAB_GOAL_METRICS)
    critical = {m for m in lab if policy.metrics[m].criticality == "critical"}
    assert critical == {"1769"}


def test_the_critical_metric_raises_an_alert_and_the_standard_one_does_not(policy):
    harm = json.loads((REAL / "i4_s3_evidence_661.json").read_text(encoding="utf-8"))
    noise = json.loads((REAL / "i4_s3_evidence_657.json").read_text(encoding="utf-8"))
    v = stats.evaluate(harm, policy)
    assert v.alert is True and v.priority == "HIGH" and v.critical_metrics == ["381"]
    assert stats.evaluate(noise, policy).alert is False
