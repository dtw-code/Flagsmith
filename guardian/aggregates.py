"""Inference for the MEAN metric family, from the three numbers Flagsmith already reports per arm.

Pure maths. No policy, no raw Flagsmith field names, no clock. `stats.py` owns the ladder and every
threshold; this module only answers "given n, sum and sum_squares for two arms, what is the relative
lift, its interval, and the probability the arm is higher?".

Why this module exists (D-N-01): `occurrence` metrics arrive with an `inference` block computed by
Flagsmith, and the ladder reads it. Whether Flagsmith populates that block for a `count`/`sum`/`mean`
metric is UNVERIFIED - no recorded payload has one. So the engine must be able to supply the same four
numbers itself, and the numbers it supplies must be *structurally* what the ladder was calibrated on.

That is the whole reason for the log-ratio form below rather than a plain difference of means. The
recorded occurrence payload (experiment 438) behaves as
    r = value_arm / value_control      lift = r - 1
    se_lift = r * se_log               interval = lift +/- z * se_lift
    P(arm higher) = Phi(lift / se_lift)
and the thresholds in policy.yaml (`severe_min_relative_worsening`, `winner_min_win_probability`, the
G5 interval/probability agreement check) were all approved against numbers of that shape. Using the
same shape for means means a threshold keeps its meaning across both families. The only thing that
differs is where `se_log` comes from: a binomial proportion for occurrence, the sample variance
carried in `sum_squares` for a mean.

**The distribution is normal, not Student's t** (D-N-02). `requirements.txt` has no scipy, and the
ladder refuses an arm below `min_identities_per_variation` (50) long before any of this runs, where z
and t differ by under 3%. Implementing the t CDF to shave that would add a dependency or a special
function for no decision that could change. If that floor is ever lowered below ~30, revisit this.

Every function reports a refusal as a code instead of raising or guessing: a degenerate payload must
become a reason on the verdict, never a crash and never a fabricated number (operating rule 1).
"""
from __future__ import annotations

import math
from dataclasses import dataclass

# Refusal codes. `stats.py` maps these onto reasons; they are not thresholds.
TOO_FEW = "too_few_identities"           # n < 2: a sample variance needs two observations
MISSING = "missing_moments"              # n, sum or sum_squares absent from the payload
NEGATIVE_VARIANCE = "negative_variance"  # sum_squares contradicts sum: not our numbers to fix
DEGENERATE = "degenerate_variance"       # zero spread in both arms: no interval can be honest
BASELINE = "zero_baseline"               # a mean at or below zero: a RELATIVE lift is undefined

MIN_N = 2                                # structural: the (n - 1) in a sample variance


@dataclass(frozen=True)
class MeanStats:
    """One arm's first two moments, as a mean and the standard error of that mean."""

    n: int
    mean: float
    variance: float      # sample variance, the (n - 1) denominator
    se: float            # standard error of the mean


def normal_cdf(x: float) -> float:
    """Phi(x). The same function the fixture generator uses, so fixtures and engine agree."""
    return (1 + math.erf(x / math.sqrt(2))) / 2


def mean_stats(n: int | None, total: float | None, sum_squares: float | None) -> tuple[MeanStats | None, str | None]:
    """(stats, None) or (None, refusal code).

    `total` is the sum of the per-identity values and `sum_squares` the sum of their squares, which is
    what makes this possible at all: those two moments plus n give the mean and its spread without ever
    seeing an individual observation.
    """
    if n is None or total is None or sum_squares is None:
        return None, MISSING
    if n < MIN_N:
        return None, TOO_FEW
    mean = total / n
    # s^2 = (sum(x^2) - (sum x)^2 / n) / (n - 1)
    ss = sum_squares - (total * total) / n
    if ss < 0:
        # Only reachable when the payload's moments contradict each other (or lost precision). Saying
        # so is the honest answer; clamping to zero would invent a certainty the data does not carry.
        return None, NEGATIVE_VARIANCE
    variance = ss / (n - 1)
    return MeanStats(n=int(n), mean=mean, variance=variance, se=math.sqrt(variance / n)), None


def inference(control: MeanStats, arm: MeanStats, z: float, baseline_tolerance: float
              ) -> tuple[dict | None, str | None]:
    """The four numbers the ladder reads, in the same convention as a Flagsmith inference block.

    Returns `{"lift", "ci_low", "ci_high", "p_higher"}` where `lift` is the RAW relative change
    (positive means the arm's value is higher, not that the arm is better - `stats.normalise` applies
    the metric's direction afterwards) and `p_higher` is P(arm value is higher). The caller turns that
    into a good-direction `chance_to_win`, exactly as it does for a Flagsmith-supplied block.
    """
    if control.mean <= baseline_tolerance or arm.mean <= baseline_tolerance:
        # A relative lift divides by the control mean, and the log-ratio standard error divides by
        # both. At or below zero neither is defined, and the ladder has no absolute-difference path.
        return None, BASELINE
    r = arm.mean / control.mean
    se_log = math.sqrt((control.se / control.mean) ** 2 + (arm.se / arm.mean) ** 2)
    if se_log <= 0:
        # Both arms perfectly uniform. The limit says "certain", which from a finite sample is an
        # overreach the ladder would read as a winner, so refuse and let the verdict say why.
        return None, DEGENERATE
    lift = r - 1
    se_lift = r * se_log
    return {"lift": lift, "ci_low": lift - z * se_lift, "ci_high": lift + z * se_lift,
            "p_higher": normal_cdf(lift / se_lift)}, None


def mean_lower_bound(s: MeanStats, z: float) -> float:
    """The conservative end of the arm's own mean, for an absolute ceiling comparison.

    The proportion family compares a ceiling against the Wilson LOWER bound, so that a breach needs
    even the cautious reading of the data to be above the ceiling. This is that same bound for a mean.
    """
    return s.mean - z * s.se
