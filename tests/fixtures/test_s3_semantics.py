"""S3, settled: `chance_to_win` is reported in the metric's GOOD direction (I4).

This pins the one live observation that could settle it, so a later refactor cannot quietly flip
the convention back. The payload in `fixtures/real/i4_s3_evidence_661.json` was recorded from
experiment 661 "Guardian Payment Failure Test", built in the Flagsmith UI for exactly this purpose:
a **decrease** metric (381 "Payment Failure Rate") with a deliberately bad variant.

Why only a decrease metric can settle it (see `checkpoints/I3.md`): for an `increase` metric,
"probability the variant is better" and "probability the metric is higher" are the same sentence.
Three live increase metrics at I3 were monotone and sign-consistent and still proved nothing.

Here they are forced apart. The variant made the failure rate **worse** - 85.04% against the
control's 49.58%, a relative lift of +0.7153 whose interval [+0.4770, +0.9536] excludes zero - and
Flagsmith reports `chance_to_win = 0.0000`. The metric is unambiguously *higher* in the variant, so
a `chance_to_win` meaning "probability the metric is higher" would have to be near 1. It is 0.
Therefore the probability is about the variant being BETTER, in the metric's own good direction.

The second half matters just as much: `lift` does NOT follow that convention. It is the raw relative
change in the metric (+0.7153 here, positive for a *worse* variant on a decrease metric), while
`chance_to_win` is good-direction. The two disagree in sign on every decrease metric, which is
precisely the trap `stats.normalise` exists to absorb - and gate G5 catches it if the policy is set
the wrong way, which the second test proves.
"""
from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path

import pytest

from guardian import stats
from guardian.policy import load as load_policy

ROOT = Path(__file__).resolve().parent.parent.parent
EVIDENCE = ROOT / "fixtures" / "real"


@pytest.fixture(scope="module")
def policy():
    return load_policy(ROOT / "policy.yaml")


def evidence(name: str) -> dict:
    return json.loads((EVIDENCE / name).read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def harm() -> dict:
    """Experiment 661: decrease metric, deliberately bad variant. The S3 witness."""
    return evidence("i4_s3_evidence_661.json")


@pytest.fixture(scope="module")
def aa() -> dict:
    """Experiment 657 "Parity Check A/A Test": the noise control for the same run."""
    return evidence("i4_s3_evidence_657.json")


def row(verdict) -> dict:
    rows = [r for r in verdict.rows if r.get("win_n") is not None]
    assert len(rows) == 1, "one treatment arm was recorded"
    return rows[0]


# ----------------------------------------------------------------- the recorded numbers
def test_the_witness_payload_is_the_one_that_can_settle_s3(harm):
    """A guard on the fixture itself: a decrease metric with inference computed in BOTH arms.

    Without this, a future re-recording could replace the payload with one that cannot distinguish
    the two semantics, and the tests below would pass vacuously.
    """
    metric = harm["experiment"]["metrics"][0]
    assert metric["expected_direction"] == "decrease", \
        "an increase metric cannot separate good_direction from metric_higher"
    arms = harm["results"]["results"]["payload"]["metrics"][0]["variants"]
    assert set(arms) == {"control", "Variant_1"}
    assert all(a["n"] >= 200 and a["sum"] >= stats_floor() for a in arms.values()), \
        "both arms must clear the 5-conversion floor or Flagsmith computes no inference"


def stats_floor() -> int:
    from guardian.sim.traffic import CONVERSION_FLOOR
    return CONVERSION_FLOOR


def test_the_metric_is_higher_in_the_variant_and_the_win_probability_is_zero(harm, policy):
    """The whole argument in four numbers."""
    v = stats.evaluate(harm, policy)
    r = row(v)
    assert r["rate_arm"] > r["rate_control"], "the variant's failure rate is higher"
    assert r["lift"] > 0.7, "`lift` is the RAW relative change, not adjusted for good direction"
    assert r["ci_low"] > 0, "the interval excludes zero, so the degradation is real"
    assert r["chance_to_win"] == pytest.approx(0.0, abs=1e-6), \
        "P(metric higher) would be ~1 here; it is 0, so this is P(variant is better)"


# ----------------------------------------------------------------- the two readings
def test_good_direction_reads_the_payload_as_severe_harm(harm, policy):
    """The correct setting: a worse variant on a decrease metric is harm, and is seen as harm."""
    assert policy.win_probability_semantics == "good_direction", \
        "policy.yaml must carry the setting this milestone settled"
    v = stats.evaluate(harm, policy)
    assert v.verdict == "SEVERE_HARM"
    assert "severe_harm" in v.codes()
    assert "direction_semantics" not in v.codes(), "G5 must be satisfied by the correct setting"
    r = row(v)
    assert r["lift_n"] < 0, "normalised, a worse variant is negative"
    assert r["win_n"] == pytest.approx(0.0, abs=1e-6)


def test_metric_higher_is_contradicted_by_the_payload_and_g5_catches_it(harm, policy):
    """The wrong setting does not merely mislabel - G5 refuses the data outright.

    This is the evidence that G5 is a real guard rather than a decorative one: read these same
    numbers as "probability the metric is higher" and the interval (variant clearly worse) and the
    probability (now 1.0, i.e. variant clearly better) disagree about which way is better, so the
    ladder lands on DATA_UNTRUSTED and takes the no-action branch instead of acting on a verdict
    built from a contradiction.
    """
    v = stats.evaluate(harm, replace(policy, win_probability_semantics="metric_higher"))
    assert "direction_semantics" in v.codes()
    assert v.verdict == "DATA_UNTRUSTED"
    assert row(v)["win_n"] == pytest.approx(1.0, abs=1e-6), "1 - 0, the inverted reading"


# ----------------------------------------------------------------- the noise control
def test_the_a_a_experiment_is_noise_under_either_reading(aa, policy):
    """657 is an A/A: same variant both sides, so a near-0.5 probability is the expected result.

    It is an `increase` metric, so by construction it CANNOT settle S3 - both readings agree. Its
    job is the opposite: to show the instrument reads ~0.5 at the null, which is what makes the
    0.0000 in experiment 661 meaningful rather than an artefact of how the traffic was generated.
    """
    r = row(stats.evaluate(aa, policy))
    assert abs(r["lift"]) < 0.05, "an A/A test should show no material lift"
    assert 0.4 < r["chance_to_win"] < 0.6, "and a win probability near a coin flip"
    for sem in ("good_direction", "metric_higher"):
        v = stats.evaluate(aa, replace(policy, win_probability_semantics=sem))
        assert v.verdict == "INCONCLUSIVE"
        assert "direction_semantics" not in v.codes()


def test_the_a_a_experiment_does_not_trip_any_harm_or_winner_verdict(aa, policy):
    v = stats.evaluate(aa, policy)
    assert v.harmful_arms == [] and v.candidates == []
    assert v.winner_seen is False
