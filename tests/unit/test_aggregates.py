"""`guardian.aggregates`: the mean family's arithmetic, checked against textbook values.

These are the tests that have to be right by hand rather than by agreement with the engine, so the
expected numbers come from `statistics` or are written out longhand. The last test in the file pins
the module against the fixture generator - if those two ever disagree, a mean fixture's expected
verdict stops meaning anything, because both sides would have moved together.
"""
import math
import statistics

import pytest

from tests.conftest import load_generator
from guardian import aggregates as agg

gen = load_generator()

# A sample small enough to check by hand: n=8, sum=40, sum of squares=232.
SAMPLE = [2, 4, 4, 4, 5, 5, 7, 9]
N, TOTAL, SQ = len(SAMPLE), float(sum(SAMPLE)), float(sum(x * x for x in SAMPLE))


def test_normal_cdf_known_points():
    assert agg.normal_cdf(0) == pytest.approx(0.5)
    assert agg.normal_cdf(1.96) == pytest.approx(0.975, abs=5e-5)
    assert agg.normal_cdf(-1.96) == pytest.approx(0.025, abs=5e-5)


def test_mean_stats_matches_statistics_module():
    s, err = agg.mean_stats(N, TOTAL, SQ)
    assert err is None
    assert s.mean == pytest.approx(statistics.mean(SAMPLE))
    assert s.variance == pytest.approx(statistics.variance(SAMPLE))      # the (n-1) denominator
    assert s.se == pytest.approx(statistics.stdev(SAMPLE) / math.sqrt(N))


def test_mean_stats_needs_two_observations():
    assert agg.mean_stats(1, 5.0, 25.0) == (None, agg.TOO_FEW)
    assert agg.mean_stats(0, 0.0, 0.0) == (None, agg.TOO_FEW)


@pytest.mark.parametrize("args", [(None, 1.0, 1.0), (10, None, 1.0), (10, 1.0, None)])
def test_mean_stats_reports_absent_moments(args):
    """`sum_squares` is not guaranteed to be in the payload, and absent is not zero."""
    assert agg.mean_stats(*args) == (None, agg.MISSING)


def test_mean_stats_refuses_moments_that_contradict_each_other():
    # sum_squares below sum^2/n is arithmetically impossible, so the payload is wrong, not the spread.
    s, err = agg.mean_stats(100, 500.0, 2000.0)      # sum^2/n = 2500 > 2000
    assert (s, err) == (None, agg.NEGATIVE_VARIANCE)


def test_zero_spread_reduces_but_yields_no_interval():
    """Every identity reporting the same value is a real payload, and an honest refusal.

    The limit of the interval is a point and the limit of the probability is certainty. Taking that
    literally would hand the ladder a winner on the strength of 400 identical numbers, so the
    variance reduces fine and the *inference* is what refuses.
    """
    s, err = agg.mean_stats(400, 400 * 7.0, 400 * 49.0)
    assert err is None and s.variance == pytest.approx(0) and s.se == pytest.approx(0)
    assert agg.inference(s, s, 1.96, 1e-9) == (None, agg.DEGENERATE)


@pytest.mark.parametrize("control_mean,arm_mean", [(0.0, 5.0), (5.0, 0.0), (-3.0, 5.0), (5.0, -3.0)])
def test_relative_lift_is_undefined_around_zero(control_mean, arm_mean):
    """The ladder is relative-only, so a mean at or below zero has no answer this module can give."""
    def st(mean):
        s, err = agg.mean_stats(100, 100 * mean, 100 * mean * mean + 99 * 4.0)
        assert err is None
        return s
    assert agg.inference(st(control_mean), st(arm_mean), 1.96, 1e-9)[1] == agg.BASELINE


def _stats(n, mean, sd):
    total, sq = gen.moments(n, mean, sd)
    s, err = agg.mean_stats(n, total, sq)
    assert err is None
    return s


def test_inference_shape_and_direction():
    c, a = _stats(4000, 12.5, 8.0), _stats(4000, 13.4, 8.0)
    inf, err = agg.inference(c, a, 1.96, 1e-9)
    assert err is None
    assert inf["lift"] == pytest.approx(13.4 / 12.5 - 1)          # relative, as Flagsmith reports it
    assert inf["ci_low"] < inf["lift"] < inf["ci_high"]           # gate G5 asks exactly this
    assert inf["p_higher"] > 0.5                                  # the arm's value really is higher
    # The interval is symmetric about the lift, which is the form the recorded payload shows.
    assert inf["lift"] - inf["ci_low"] == pytest.approx(inf["ci_high"] - inf["lift"])


def test_more_separation_raises_the_probability():
    c = _stats(4000, 12.5, 8.0)
    ps = [agg.inference(c, _stats(4000, mean, 8.0), 1.96, 1e-9)[0]["p_higher"]
          for mean in (12.6, 12.9, 13.4)]
    assert ps == sorted(ps), "a wider gap cannot be less convincing"


def test_more_noise_lowers_the_probability():
    c_tight, c_loose = _stats(4000, 12.5, 2.0), _stats(4000, 12.5, 20.0)
    tight = agg.inference(c_tight, _stats(4000, 12.9, 2.0), 1.96, 1e-9)[0]
    loose = agg.inference(c_loose, _stats(4000, 12.9, 20.0), 1.96, 1e-9)[0]
    assert tight["p_higher"] > loose["p_higher"]
    assert (tight["ci_high"] - tight["ci_low"]) < (loose["ci_high"] - loose["ci_low"])


def test_a_null_effect_sits_at_half():
    c = _stats(4000, 12.5, 8.0)
    inf, _ = agg.inference(c, _stats(4000, 12.5, 8.0), 1.96, 1e-9)
    assert inf["lift"] == pytest.approx(0) and inf["p_higher"] == pytest.approx(0.5)


def test_mean_lower_bound_is_the_cautious_end():
    s = _stats(4000, 180.0, 40.0)
    assert agg.mean_lower_bound(s, 1.96) == pytest.approx(180.0 - 1.96 * s.se)
    assert agg.mean_lower_bound(s, 1.96) < s.mean
    assert agg.mean_lower_bound(s, 0) == pytest.approx(s.mean)       # no z, no caution


def test_the_engine_and_the_fixture_generator_agree():
    """The generator derives a mean fixture's inference; the engine derives it when none is sent.

    A mean fixture's expected verdict is only evidence if these two formulas are the same one. This
    is the test that would fail if either side were tuned on its own.
    """
    for control, arm, sign in [((4000, 12.5, 8.0), (4000, 13.4, 8.0), 1),
                               ((4000, 180.0, 40.0), (4000, 300.0, 70.0), -1),
                               ((100, 2.0, 1.0), (100, 1.8, 1.0), -1)]:
        theirs = gen.derive_mean(control, arm, sign)
        ours, err = agg.inference(_stats(*control), _stats(*arm), gen.Z95_MEAN, 1e-9)
        assert err is None
        for key in ("lift", "ci_low", "ci_high"):
            assert ours[key] == pytest.approx(theirs[key]), key
        # The generator reports in the metric's good direction; ours answers "is it higher?".
        expected = theirs["chance_to_win"] if sign > 0 else 1 - theirs["chance_to_win"]
        assert ours["p_higher"] == pytest.approx(expected)
