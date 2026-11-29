"""The mean family against a REAL recorded payload: live experiment 1542, metric 1613 `lesson_load_ms`.

Everything about the mean family was designed against `occurrence` payloads plus Flagsmith's own
`create_metric` schema, with one question left open at build time (`D-N-02`): **does Flagsmith even
populate `inference` for a mean metric?** No recorded payload had one, so the engine was given the
ability to compute its own as a fallback.

Experiment 1542 answers it, and these tests pin the answer down so it cannot quietly stop being true:

* Flagsmith **does** report `lift`, `ci_low`, `ci_high` and `chance_to_win` for a mean metric.
* `sum_squares` is a real second moment there, not a copy of `sum` as it is for occurrence.
* `lift` is relative and `chance_to_win` is in the metric's good direction - the same conventions the
  occurrence ladder was calibrated on, which is what makes one ladder legitimate for both families.
* The inference the engine computes from n/sum/sum_squares **reproduces Flagsmith's own numbers**: the
  lift and the win probability to floating point, the interval to 1e-9 (`D-N-07`).

That last one is the real payoff. It means the fallback path is not an approximation we tolerate in
Flagsmith's absence - it is the same calculation, checked against the source.
"""
import json
from dataclasses import replace
from pathlib import Path

import pytest

from tests.conftest import ROOT
from guardian import aggregates as agg, mapping, policy as pol, stats, verdicts

EXP, METRIC = 1542, "1613"
EVIDENCE = verdicts.real_evidence(EXP)

# policy.yaml itself now judges this experiment: `mean` was approved on 2026-11-28 after the live run
# below, together with an entry for metric 1613 and 1542 -> 1613 in `primary_metric_map` (D-N-08). So
# LIVE is the approved policy, unmodified - which is what makes the end-to-end assertions here real
# rather than a statement about a policy nobody has agreed to.
LIVE = pol.load(ROOT / "policy.yaml")
# The gate still refuses the metric when a policy does not name its aggregation.
OCCURRENCE_ONLY = replace(LIVE, supported_aggregations=("occurrence",))


def _snapshot():
    return mapping.to_evidence_snapshot(EVIDENCE)


def _arms():
    m = _snapshot().metric(int(METRIC)) or _snapshot().metrics[0]
    return {a.variation: a for a in m.arms}


# ---------------------------------------------------------------- what the payload actually shows
def test_the_recorded_experiment_really_aggregates_by_mean():
    m = _snapshot().metrics[0]
    assert m.aggregation == "mean" and m.expected_direction == "decrease"
    assert str(m.metric_id) == METRIC and m.matched_in_details


def test_flagsmith_does_report_an_inference_for_a_mean_metric():
    """The question the computed-inference path was built for. Recorded here so a regression shows."""
    arms = _arms()
    treatments = [a for a in arms.values() if not a.is_control]
    assert treatments, "the payload should carry treatment arms"
    for a in treatments:
        assert None not in (a.lift, a.ci_low, a.ci_high, a.win_probability), a.variation
    assert arms["control"].lift is None, "control still carries no inference entry"


def test_sum_squares_is_a_real_second_moment_here():
    """For occurrence, sum_squares == sum (a 0/1 value squared is itself). Not so for a mean."""
    for name, a in _arms().items():
        assert a.sum_squares is not None and a.sum_squares != a.total, name
        s, err = agg.mean_stats(a.n, a.total, a.sum_squares)
        assert err is None and s.variance > 0, name


def test_the_metric_value_is_sum_over_n():
    for name, a in _arms().items():
        assert a.metric_value == pytest.approx(a.total / a.n), name
    assert _arms()["control"].metric_value > 1, "a latency in ms is not a proportion"


def test_lift_is_relative_to_control_in_this_payload_too():
    control = _arms()["control"]
    for name, a in _arms().items():
        if a.is_control:
            continue
        expected = (a.total / a.n) / (control.total / control.n) - 1
        assert a.lift == pytest.approx(expected, abs=1e-12), name


def test_chance_to_win_is_in_the_good_direction():
    """1613 is a `decrease` metric: the arm with the LOWER latency must be the one with the higher
    chance to win. This is the live confirmation of `win_probability_semantics: good_direction` for
    the mean family, the same way experiment 661 settled it for occurrence (S3)."""
    treatments = [a for a in _arms().values() if not a.is_control]
    by_value = sorted(treatments, key=lambda a: a.metric_value)
    assert by_value[0].win_probability > by_value[-1].win_probability
    assert by_value[0].metric_value < by_value[-1].metric_value


# ---------------------------------------------------------------- the engine against the source
@pytest.mark.parametrize("arm", [a for a in ("Variant_1", "Variant_2")])
def test_our_arithmetic_reproduces_flagsmiths_own_numbers(arm):
    arms = _arms()
    if arm not in arms:
        pytest.skip(f"{arm} is not in the recorded payload")
    control, treatment = arms["control"], arms[arm]
    cs, e1 = agg.mean_stats(control.n, control.total, control.sum_squares)
    ts, e2 = agg.mean_stats(treatment.n, treatment.total, treatment.sum_squares)
    assert (e1, e2) == (None, None)
    ours, err = agg.inference(cs, ts, LIVE.mean_z, LIVE.zero_baseline_tolerance)
    assert err is None
    assert ours["lift"] == pytest.approx(treatment.lift, abs=1e-12)
    assert ours["ci_low"] == pytest.approx(treatment.ci_low, abs=1e-9)
    assert ours["ci_high"] == pytest.approx(treatment.ci_high, abs=1e-9)
    # `decrease` metric: Flagsmith's good-direction probability is P(lower) = 1 - P(higher).
    assert 1 - ours["p_higher"] == pytest.approx(treatment.win_probability, abs=1e-12)


def test_the_interval_implies_the_exact_quantile_not_1_96():
    """Why `mean_z` is 1.959963985 (D-N-07). With 1.96 the interval is out by ~1e-6 - small, but it
    would be our rounding showing up in a number attributed to Flagsmith."""
    arms = _arms()
    control = arms["control"]
    cs, _ = agg.mean_stats(control.n, control.total, control.sum_squares)
    for name, a in arms.items():
        if a.is_control:
            continue
        ts, _ = agg.mean_stats(a.n, a.total, a.sum_squares)
        unit, _ = agg.inference(cs, ts, 1.0, 1e-9)          # z=1 exposes the raw se_lift
        se_lift = unit["ci_high"] - unit["lift"]
        implied = (a.ci_high - a.lift) / se_lift
        assert implied == pytest.approx(1.959963985, abs=1e-8), name


# ---------------------------------------------------------------- the ladder end to end
def test_a_policy_that_does_not_name_mean_refuses_it():
    """The gate, on live data: without `mean` in `supported_aggregations` this evidence is untrusted
    however good it looks. This is what every install sees until someone widens that list (D-N-03)."""
    v = stats.evaluate(EVIDENCE, OCCURRENCE_ONLY)
    assert v.verdict == "DATA_UNTRUSTED" and "unsupported_aggregation" in v.codes()


def test_the_approved_policy_reaches_the_verdict_with_no_override():
    """The committed policy.yaml, unmodified, produces the verdict the live monitor cycle produced.

    This is the assertion that the configuration in the repo is the configuration that was tested:
    `guardian watch` over live Flagsmith created a HARMFUL_VARIANT rollback proposal for 1542 on
    2026-11-28, and this reproduces it from the recorded payload with no in-memory tweaks.
    """
    v = stats.evaluate(EVIDENCE, LIVE)
    assert v.verdict == "HARMFUL_VARIANT" and v.harmful_arms == ["Variant_2"]
    assert v.safe_state == "Variant_1", "the faster arm is the safe state, not control"
    assert LIVE.primary_metric_map[str(EXP)] == METRIC
    # ...and it goes unused here: harm is decided before the winner rows, so the ladder never asks
    # which metric is primary. Asserted rather than left implicit, because a reader comparing this
    # verdict with policy.yaml would otherwise expect to see 1613 named on it.
    assert v.primary_metric is None


def test_the_ladder_reaches_a_real_verdict_once_the_family_is_on():
    v = stats.evaluate(EVIDENCE, LIVE)
    assert v.verdict == "HARMFUL_VARIANT"
    assert v.harmful_arms == ["Variant_2"], "the slower arm is the harmful one"
    assert v.next_node == "create_rollback_proposal"
    rows = {r["arm"]: r for r in v.rows}
    assert all(r["family"] == "mean" and r["inference_source"] == "flagsmith" for r in rows.values())
    # A mean row carries no Wilson bound, and with no ceiling declared nothing breaches.
    assert all(r["wilson_low_arm"] is None and r["ceiling"] is None for r in rows.values())


def test_the_same_verdict_is_reached_from_the_moments_alone():
    """Strip Flagsmith's inference and let the engine compute it: same verdict, same harmful arm.

    This is the case the fallback exists for, run against real numbers rather than a fixture we
    generated ourselves.
    """
    stripped = json.loads(json.dumps(EVIDENCE, default=str))
    block = stripped["results"]
    block = block["results"] if isinstance(block.get("results"), dict) else block
    block["payload"]["metrics"][0]["inference"] = {}

    computed = stats.evaluate(stripped, replace(LIVE, allow_computed_inference=True))
    reported = stats.evaluate(EVIDENCE, LIVE)
    assert computed.verdict == reported.verdict == "HARMFUL_VARIANT"
    assert computed.harmful_arms == reported.harmful_arms
    assert "inference_computed" in computed.codes()

    ours = {r["arm"]: r for r in computed.rows}
    theirs = {r["arm"]: r for r in reported.rows}
    assert set(ours) == set(theirs)
    for arm, r in ours.items():
        assert r["inference_source"] == "guardian"
        assert r["lift"] == pytest.approx(theirs[arm]["lift"], abs=1e-12), arm
        assert r["win_n"] == pytest.approx(theirs[arm]["win_n"], abs=1e-12), arm
        assert r["ci_low_n"] == pytest.approx(theirs[arm]["ci_low_n"], abs=1e-9), arm
        assert r["ci_high_n"] == pytest.approx(theirs[arm]["ci_high_n"], abs=1e-9), arm


def test_without_the_opt_in_the_stripped_payload_blocks():
    stripped = json.loads(json.dumps(EVIDENCE, default=str))
    block = stripped["results"]
    block = block["results"] if isinstance(block.get("results"), dict) else block
    block["payload"]["metrics"][0]["inference"] = {}
    v = stats.evaluate(stripped, LIVE)
    assert v.verdict == "DATA_UNTRUSTED"
    assert {"computed_inference_disabled", "missing_inference"} <= set(v.codes())


def test_the_recorded_fixture_holds_no_key():
    for name in (f"call_get_experiment_{EXP}.json", f"call_get_experiment_results_{EXP}.json",
                 f"call_get_experiment_exposures_{EXP}.json"):
        text = (ROOT / "fixtures" / "real" / name).read_text(encoding="utf-8")
        assert "fs_master" not in text and "Api-Key" not in text
        assert Path(ROOT / "fixtures" / "real" / name).exists()
