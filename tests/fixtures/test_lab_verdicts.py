"""The five LearnLoop lab experiments, replayed from the payloads Flagsmith really returned.

Project 56888 / Development 121707, 2026-11-28, driven by ~3,060 simulated learners out of
`Flagsmith_dummy_app/experiment_lab`. One experiment per rung of the ladder, so every verdict the
system can reach has a live payload behind it rather than a hand-written fixture:

    1724  E1 pricing layout    WINNER            create_rollout_proposal
    1725  E2 quiz timer        HARMFUL_VARIANT   create_rollback_proposal
    1726  E3 help widget       SYSTEMIC_FAILURE  notify_only        (HIGH, alert)
    1727  E4 lesson loading    SEVERE_HARM       create_rollback_proposal   <- the MEAN metric
    1728  E5 streak reminder   INCONCLUSIVE      record_no_decision

These run under the SHIPPED `policy.yaml`, unmodified. That is the point: the thresholds are not
tuned per experiment, the traffic is - `learnloop/knobs.py` in the app says by how much and why.
"""
import pytest

from tests.conftest import ROOT
from guardian import policy as pol, stats, verdicts

LIVE = pol.load(ROOT / "policy.yaml")

LAB = {
    1724: ("WINNER", "create_rollout_proposal"),
    1725: ("HARMFUL_VARIANT", "create_rollback_proposal"),
    1726: ("SYSTEMIC_FAILURE", "notify_only"),
    1727: ("SEVERE_HARM", "create_rollback_proposal"),
    1728: ("INCONCLUSIVE", "record_no_decision"),
}


@pytest.fixture(scope="module")
def judged():
    return {eid: stats.evaluate(verdicts.real_evidence(eid), LIVE) for eid in LAB}


@pytest.mark.parametrize("exp_id", sorted(LAB))
def test_each_lab_experiment_reaches_the_verdict_it_was_built_for(judged, exp_id):
    verdict, node = LAB[exp_id]
    v = judged[exp_id]
    assert (v.verdict, v.next_node) == (verdict, node)


def test_the_five_verdicts_are_all_different(judged):
    """The lab's whole purpose: one live experiment per rung, none of them duplicated."""
    assert len({v.verdict for v in judged.values()}) == len(LAB)


# ---- E1: a winner needs both halves of the rule ------------------------------------------------
def test_the_winner_clears_the_probability_and_keeps_its_interval_above_zero(judged):
    v = judged[1724]
    assert v.candidates == ["Variant_1"]
    row = next(r for r in v.rows if r["arm"] == "Variant_1")
    assert row["win_n"] >= LIVE.winner_min_win_probability
    assert row["ci_low_n"] > 0, "winner_rule is `both`, so a interval touching zero is only borderline"
    assert "primary_metric_inferred" not in v.codes(), "policy.yaml names 1767 explicitly"


# ---- E2 vs E4: the only thing separating harmful from severe is the size of the worsening -------
def test_the_harmful_variant_is_under_the_severe_bar_and_the_severe_one_is_over(judged):
    harmful = next(r for r in judged[1725].rows if r["arm"] == "Variant_1")
    severe = next(r for r in judged[1727].rows if r["arm"] == "Variant_1")
    bar = LIVE.severe_min_relative_worsening
    assert -harmful["lift_n"] < bar < -severe["lift_n"]
    for row in (harmful, severe):
        assert row["win_n"] <= LIVE.harm_max_win_probability
        assert row["ci_high_n"] < 0, "both intervals exclude zero; only the magnitude differs"


def test_the_harm_verdicts_name_the_arm_to_roll_back_to(judged):
    for exp_id in (1725, 1727):
        v = judged[exp_id]
        assert v.harmful_arms == ["Variant_1"]
        assert v.safe_state == "control", "with one treatment arm, control is the only safe state"


# ---- E3: a control-side breach outranks everything below it ------------------------------------
def test_the_systemic_failure_is_a_control_breach_and_only_notifies(judged):
    v = judged[1726]
    row = next(r for r in v.rows if r["arm"] == "Variant_1")
    assert row["breach_control"] is True, "SYSTEMIC_FAILURE is CONTROL breaching, not the variant"
    assert row["wilson_low_control"] > row["ceiling"]
    assert v.priority == "HIGH" and v.alert is True and v.critical_metrics == ["1769"]
    assert v.next_node == "notify_only", "no rollback proposal: a rollback would not help"


def test_the_systemic_failure_outranks_the_variant_being_slightly_better(judged):
    """The variant actually has a lower ticket rate here, and it changes nothing.

    That is the rung order working: the ceiling check sits above harm and winner, so an experiment
    whose control is already broken never produces a rollout or a rollback.
    """
    row = next(r for r in judged[1726].rows if r["arm"] == "Variant_1")
    assert row["rate_arm"] < row["rate_control"]
    assert judged[1726].verdict == "SYSTEMIC_FAILURE"


# ---- E4: the mean family, end to end -----------------------------------------------------------
def test_the_severe_harm_is_judged_as_a_mean_not_a_rate(judged):
    row = next(r for r in judged[1727].rows if r["arm"] == "Variant_1")
    assert (row["family"], row["aggregation"]) == ("mean", "mean")
    assert row["inference_source"] == "flagsmith", "Flagsmith reports its own inference for a mean metric"
    assert row["wilson_low_arm"] is None, "a Wilson interval on an unbounded value would be a lie"
    assert row["rate_control"] > 1000, "the value is milliseconds, not a rate in [0,1]"
    assert "inference_computed" not in judged[1727].codes()


# ---- E5: two goal metrics and no primary named --------------------------------------------------
def test_the_inconclusive_experiment_cannot_reach_a_winner_at_all(judged):
    v = judged[1728]
    assert "no_primary_metric" in v.codes()
    assert v.primary_metric is None
    assert v.candidates == []
    goals = {r["metric"] for r in v.rows if r["role"] == "goal"}
    assert goals == {"1771", "1772"}, "two goal metrics is what stops the primary being inferred"


def test_the_inconclusive_numbers_also_clear_neither_bar(judged):
    """Belt and braces: even with a primary named, nothing here would move."""
    for row in judged[1728].rows:
        assert LIVE.harm_max_win_probability < row["win_n"] < LIVE.winner_min_win_probability


# ---- the integrity gates behaved the same for all five -----------------------------------------
def test_none_of_the_five_was_blocked_by_an_integrity_gate(judged):
    for exp_id, v in judged.items():
        assert v.verdict not in ("DATA_UNTRUSTED", "COLLECTING_DATA"), exp_id
        assert "stale_results" not in v.codes(), f"{exp_id} was refreshed before it was read"
        assert "metric_undeclared" not in v.codes(), f"{exp_id} has every metric declared in policy.yaml"


def test_srm_is_unknown_on_all_five_as_it_is_everywhere_on_this_instance(judged):
    """`srm_p_value` is null for every experiment this instance has ever returned.

    `allow_unknown_srm: true` is therefore a property of the instance, not a relaxed check: with it
    false the whole project would read DATA_UNTRUSTED and the lab would demonstrate nothing.
    """
    for v in judged.values():
        assert "srm_unknown" in v.codes()
        assert v.srm_warning is None
